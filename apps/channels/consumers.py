"""The website visitor's socket: /ws/widget/<widget key>/

Visitor -> server:
    {"type": "hello", "token": "...", "page": {"url", "title", "referrer"}, "language": "bn"}
    {"type": "prechat", "name", "email", "mobile"}
    {"type": "message", "text", "client_id"}
    {"type": "typing", "stopped": false}
    {"type": "seen", "status": "delivered" | "read"}
    {"type": "page", "url", "title"}
    {"type": "ping"}
Server -> visitor (all {"type", "data"}):
    welcome, message, typing, conversation, online, prechat_saved, error, pong
"""

import time

from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from apps.core.aio import db_call
from apps.core.utils import get_scope_ip

from . import widget as widget_services
from .models import ChannelAccount, Visitor, WebWidget

CLOSE_UNKNOWN_WIDGET = 4404
CLOSE_OFF = 4410
CLOSE_TOO_MANY = 4429
MAX_MESSAGES_PER_10S = 30
LIVE_COMPANY_STATUSES = ("trial", "active")


class WidgetConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.widget = await self._load_widget(self.scope["url_route"]["kwargs"]["key"])
        self.visitor = None
        self.groups_joined = []
        self.window_start, self.window_count = time.monotonic(), 0
        await self.accept()
        if self.widget is None:
            await self.send_json({"type": "error", "data": {"code": "unknown_widget"}})
            await self.close(code=CLOSE_UNKNOWN_WIDGET)
            return
        if not self.widget_live:
            await self.send_json({"type": "error", "data": {"code": "off"}})
            await self.close(code=CLOSE_OFF)
            return
        await self._join(widget_services.widgets_group(self.widget.company_id))

    async def disconnect(self, code):
        for group in self.groups_joined:
            await self.channel_layer.group_discard(group, self.channel_name)
        if self.visitor is not None:
            await self._visitor_presence(False)

    async def _join(self, group: str):
        await self.channel_layer.group_add(group, self.channel_name)
        self.groups_joined.append(group)

    async def receive_json(self, content, **kwargs):
        if self.widget is None or not isinstance(content, dict):
            return
        if not self._within_rate_limit():
            await self.close(code=CLOSE_TOO_MANY)
            return
        kind = content.get("type")
        if kind == "ping":
            if self.visitor is not None:
                await self._touch()
            await self.send_json({"type": "pong", "data": {}})
            return
        if kind == "hello":
            await self._hello(content)
            return
        if self.visitor is None:
            await self._error("hello_first")
            return
        if kind == "message":
            await self._message(content)
        elif kind == "prechat":
            errors = await db_call(widget_services.save_prechat)(
                self.visitor,
                name=str(content.get("name") or "")[:150],
                email=str(content.get("email") or "")[:254],
                mobile=str(content.get("mobile") or "")[:30],
            )
            await self.send_json({"type": "prechat_saved", "data": {"errors": errors}})
        elif kind == "typing":
            await self._typing(bool(content.get("stopped")))
        elif kind == "seen":
            status = "read" if content.get("status") == "read" else "delivered"
            await db_call(widget_services.mark_seen)(self.visitor, status)
        elif kind == "page":
            await db_call(widget_services.save_page)(
                self.visitor,
                url=str(content.get("url") or "")[:1000],
                title=str(content.get("title") or "")[:255],
            )
        else:
            await self._error("unknown_type")

    # --- steps -----------------------------------------------------------------------------------
    async def _hello(self, content):
        if self.visitor is not None:
            return
        headers = dict(self.scope.get("headers") or [])
        user_agent = headers.get(b"user-agent", b"").decode("latin-1")
        language = str(content.get("language") or "")[:20]
        ip = get_scope_ip(self.scope)
        visitor, token = await self._find_or_create_visitor(
            str(content.get("token") or ""), ip, user_agent, language
        )
        if visitor is None:
            await self._error("too_many_visitors")
            await self.close(code=CLOSE_TOO_MANY)
            return
        self.visitor = visitor
        await self._join(widget_services.visitor_group(visitor.pk))
        page = content.get("page") if isinstance(content.get("page"), dict) else {}
        if page.get("url"):
            await db_call(widget_services.save_page)(
                visitor,
                url=str(page.get("url") or "")[:1000],
                title=str(page.get("title") or "")[:255],
                referrer=str(page.get("referrer") or "")[:1000],
            )
        data = await db_call(widget_services.welcome)(visitor, token)
        await self.send_json({"type": "welcome", "data": data})
        await self._visitor_presence(True)

    async def _message(self, content):
        text = str(content.get("text") or "").strip()
        client_id = str(content.get("client_id") or "")[:64]
        if not text:
            return
        if len(text) > 5000:
            await self._error("too_long")
            return
        needs = await db_call(widget_services.needs_prechat)(self.visitor)
        if needs:
            await self._error("prechat_required")
            return
        await db_call(widget_services.visitor_says)(self.visitor, text=text, client_id=client_id)

    async def _typing(self, stopped: bool):
        conversation_id = await self._open_conversation_id()
        if conversation_id is None:
            return
        await self.channel_layer.group_send(
            f"co_{self.widget.company_id}",
            {
                "type": "push.event",
                "event": "inbox.typing",
                "data": {
                    "conversation": conversation_id,
                    "visitor": True,
                    "name": widget_services.visitor_name(self.visitor),
                    "stopped": stopped,
                },
                "ts": timezone.now().isoformat(),
            },
        )

    async def _visitor_presence(self, online: bool):
        conversation_id = await self._open_conversation_id()
        if conversation_id is None:
            return
        await self.channel_layer.group_send(
            f"co_{self.widget.company_id}",
            {
                "type": "push.event",
                "event": "inbox.visitor",
                "data": {"id": conversation_id, "conversation": conversation_id, "online": online},
                "ts": timezone.now().isoformat(),
            },
        )

    async def _error(self, code: str):
        await self.send_json({"type": "error", "data": {"code": code}})

    def _within_rate_limit(self) -> bool:
        now = time.monotonic()
        if now - self.window_start > 10:
            self.window_start, self.window_count = now, 0
        self.window_count += 1
        return self.window_count <= MAX_MESSAGES_PER_10S

    # --- events from the channel layer -----------------------------------------------------------
    async def widget_event(self, event):
        await self.send_json({"type": event["event"], "data": event.get("data") or {}})

    async def push_event(self, event):
        """Company events are not for visitors (the widget is not in company groups)."""

    # --- database --------------------------------------------------------------------------------
    @db_call
    def _load_widget(self, key: str):
        widget = WebWidget.objects.select_related("company", "channel_account").filter(key=key).first()
        if widget is None:
            return None
        self.widget_live = (
            widget.channel_account.status != ChannelAccount.Status.DISABLED
            and widget.company.status in LIVE_COMPANY_STATUSES
            and widget.company.has_feature("website_chat")
        )
        return widget

    @db_call
    def _find_or_create_visitor(self, token: str, ip, user_agent: str, language: str):
        visitor = widget_services.find_visitor(self.widget, token)
        if visitor is not None:
            Visitor.objects.filter(pk=visitor.pk).update(
                last_seen_at=timezone.now(), user_agent=user_agent[:255]
            )
            visitor.widget = self.widget
            return visitor, ""
        if not widget_services.may_create_visitor(ip):
            return None, ""
        visitor, new_token = widget_services.new_visitor(
            self.widget, ip=ip, user_agent=user_agent, language=language
        )
        visitor.widget = self.widget
        return visitor, new_token

    @db_call
    def _touch(self):
        Visitor.objects.filter(pk=self.visitor.pk).update(last_seen_at=timezone.now())

    @db_call
    def _open_conversation_id(self):
        conversation = self.visitor.conversations.exclude(status="resolved").order_by("-id").first()
        return str(conversation.public_id) if conversation else None
