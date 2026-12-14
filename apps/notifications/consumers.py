"""The one WebSocket every logged-in browser tab keeps open: /ws/app/

Browser -> server messages:
    {"type": "ping"}                                  every 25 s; answered with "pong"; keeps presence alive
    {"type": "sync", "notifications_after": <id>}     after (re)connecting: send what this tab missed
    {"type": "inbox.typing", "conversation": <id>, "note": false, "stopped": false}
                                                      the agent is typing (shown to colleagues and,
                                                      outside notes, to the website visitor)

Server -> browser messages (all {"type": ..., "data": {...}}):
    hello, pong, sync, presence.snapshot, presence.changed, presence.availability,
    notification.new, notification.read, force_logout
    + any event sent with apps.core.realtime.push_*() (later: inbox messages, typing, assignments, ...)
"""

import time
from importlib import import_module

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django_otp import DEVICE_ID_SESSION_KEY, user_has_device

from apps.core import realtime
from apps.core.aio import db_call
from apps.core.audit import IMPERSONATOR_SESSION_KEY
from apps.core.presence import get_presence, scope_key

CLOSE_NOT_LOGGED_IN = 4401
CLOSE_LOGGED_OUT = 4403
CLOSE_TOO_MANY = 4429
MAX_MESSAGES_PER_10S = 40


class AppConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        if user is None or not user.is_authenticated or not await self._session_is_valid(user.pk):
            # Accept first so the browser receives the reason, then close.
            await self.accept()
            await self.send_json({"type": "force_logout", "data": {}})
            await self.close(code=CLOSE_NOT_LOGGED_IN)
            return

        self.user_id = user.pk
        self.company_id = user.company_id
        self.availability = user.availability
        # Root using "log in as": receives the user's events but is not shown online as that user.
        self.impersonated = await self._is_impersonated()
        self.presence_scope = scope_key(self.company_id)
        self.groups_joined = [realtime.user_group(self.user_id), realtime.scope_group(self.company_id)]
        self.window_start, self.window_count = time.monotonic(), 0

        for group in self.groups_joined:
            await self.channel_layer.group_add(group, self.channel_name)
        await self.accept()

        came_online = False
        if not self.impersonated:
            came_online = await sync_to_async(get_presence().touch, thread_sensitive=False)(
                self.presence_scope, self.user_id, self.channel_name
            )
        await self.send_json(
            {
                "type": "hello",
                "data": {
                    "user_id": self.user_id,
                    "server_time": timezone.now().isoformat(),
                    "heartbeat": settings.REALTIME_HEARTBEAT_SECONDS,
                },
            }
        )
        online = await sync_to_async(get_presence().online_user_ids, thread_sensitive=False)(
            self.presence_scope
        )
        await self.send_json({"type": "presence.snapshot", "data": {"online": sorted(online)}})
        if came_online:
            await self._broadcast_presence(online=True)

    async def disconnect(self, code):
        if not hasattr(self, "user_id"):
            return
        for group in self.groups_joined:
            await self.channel_layer.group_discard(group, self.channel_name)
        if self.impersonated:
            return
        went_offline = await sync_to_async(get_presence().leave, thread_sensitive=False)(
            self.presence_scope, self.user_id, self.channel_name
        )
        if went_offline:
            await self._broadcast_presence(online=False)
            await self._save_last_seen()

    async def receive_json(self, content, **kwargs):
        if not hasattr(self, "user_id"):
            return
        if not self._within_rate_limit():
            await self.close(code=CLOSE_TOO_MANY)
            return
        kind = content.get("type") if isinstance(content, dict) else None
        if kind == "ping":
            if not self.impersonated:
                await sync_to_async(get_presence().touch, thread_sensitive=False)(
                    self.presence_scope, self.user_id, self.channel_name
                )
            await self.send_json({"type": "pong", "data": {"server_time": timezone.now().isoformat()}})
        elif kind == "sync":
            await self.send_json({"type": "sync", "data": await self._sync_payload(content)})
        elif kind == "inbox.typing":
            await self._typing(content)
        else:
            await self.send_json({"type": "error", "data": {"message": "unknown message type"}})

    # --- events from the channel layer -------------------------------------------------------------
    async def push_event(self, event):
        await self.send_json({"type": event["event"], "data": event.get("data") or {}, "ts": event.get("ts")})

    async def session_check(self, event):
        if not await self._session_is_valid(self.user_id):
            await self.send_json({"type": "force_logout", "data": {}})
            await self.close(code=CLOSE_LOGGED_OUT)

    # --- helpers -----------------------------------------------------------------------------------
    def _within_rate_limit(self) -> bool:
        now = time.monotonic()
        if now - self.window_start > 10:
            self.window_start, self.window_count = now, 0
        self.window_count += 1
        return self.window_count <= MAX_MESSAGES_PER_10S

    async def _typing(self, content):
        conversation_id = str(content.get("conversation") or "")[:40]
        if not self.company_id or not conversation_id or self.impersonated:
            return
        await self._send_typing(conversation_id, bool(content.get("note")), bool(content.get("stopped")))

    @db_call
    def _send_typing(self, conversation_id: str, note: bool, stopped: bool):
        from apps.accounts.models import User
        from apps.inbox import services as inbox

        user = User.objects.select_related("company", "role").filter(pk=self.user_id).first()
        if user is None or not user.can("inbox.reply"):
            return
        try:
            conversation = inbox.get_visible_or_404(user, user.company, conversation_id)
        except Exception:  # noqa: BLE001 - unknown or not visible: say nothing
            return
        inbox.typing(user, conversation, note=note, stopped=stopped)

    async def _broadcast_presence(self, online: bool):
        if self.company_id:
            from apps.channels import widget

            await db_call(widget.push_online)(self.company_id)
        await self.channel_layer.group_send(
            realtime.scope_group(self.company_id),
            {
                "type": "push.event",
                "event": "presence.changed",
                "data": {"user_id": self.user_id, "online": online, "availability": self.availability},
                "ts": timezone.now().isoformat(),
            },
        )

    @db_call
    def _sync_payload(self, content) -> dict:
        from apps.accounts.models import User
        from apps.notifications import services

        user = User.objects.get(pk=self.user_id)
        try:
            after = int(content.get("notifications_after") or 0)
        except (TypeError, ValueError):
            after = 0
        return {"notifications": services.since(user, after), "unread_count": services.unread_count(user)}

    @db_call
    def _save_last_seen(self):
        from apps.accounts.models import User

        User.objects.filter(pk=self.user_id).update(last_seen_at=timezone.now())

    @db_call
    def _session_is_valid(self, user_id) -> bool:
        """Re-read the session and the user from the database: still logged in, still active,
        company still allowed, two-factor step passed when the user has a device."""
        from apps.accounts.impersonation import valid_impersonator
        from apps.accounts.models import User
        from apps.accounts.services import company_access_problem

        session = self.scope.get("session")
        if session is None or not session.session_key:
            return False
        store = import_module(settings.SESSION_ENGINE).SessionStore(session.session_key)
        if str(store.get(SESSION_KEY)) != str(user_id):
            return False
        user = User.objects.select_related("company", "company__settings").filter(pk=user_id).first()
        if user is None or not user.is_active:
            return False
        if not constant_time_compare(store.get(HASH_SESSION_KEY, ""), user.get_session_auth_hash()):
            return False
        if company_access_problem(user) is not None:
            return False
        root_id = store.get(IMPERSONATOR_SESSION_KEY)
        if root_id is not None:  # root "log in as": valid while that root user may still do it
            return valid_impersonator(root_id) is not None
        return not (user_has_device(user) and not store.get(DEVICE_ID_SESSION_KEY))

    @db_call
    def _is_impersonated(self) -> bool:
        session = self.scope.get("session")
        if session is None or not session.session_key:
            return False
        store = import_module(settings.SESSION_ENGINE).SessionStore(session.session_key)
        return store.get(IMPERSONATOR_SESSION_KEY) is not None
