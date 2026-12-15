"""WhatsApp Business Cloud API, Messenger and Instagram messaging (Meta Graph API).

Each company has one webhook URL for all three (../meta_app.py). Every POST is signed by Meta with the
app secret (X-Hub-Signature-256) and may hold events for several accounts; `split_events()` cuts it into
one piece per channel (WhatsApp phone number id, Facebook page id, Instagram account id).

Window rules:
- WhatsApp: free text only within 24 hours of the customer's last message; after that only an
  approved template (the composer switches to "template only").
- Messenger / Instagram: 24 hours; with the "human agent" tag (Meta must approve it for the app)
  7 days.
"""

from __future__ import annotations

import datetime as dt
import json
import mimetypes

from django.conf import settings
from django.utils import timezone
from django.utils.translation import gettext as _

from .. import http, meta_app
from .base import (
    ChannelAdapter,
    ConnectError,
    InboundAttachment,
    InboundMessage,
    ParsedEvents,
    SendError,
    SendResult,
    StatusUpdate,
    from_timestamp,
    kind_for_mime,
)

# Meta error codes worth trying again (rate limits, temporary trouble).
RETRY_CODES = {1, 2, 4, 17, 341, 130429, 131000, 131016, 80007}
# Codes that mean the token / connection is broken: the channel is marked "needs attention".
AUTH_CODES = {10, 190, 200, 368}


def graph_url(path: str) -> str:
    return f"{settings.META_GRAPH_URL.rstrip('/')}/{path.lstrip('/')}"


def split_events(payload: dict) -> list[tuple[str, str, dict]]:
    """[(channel type, provider account id, piece)] for one webhook POST."""
    pieces = []
    kind = payload.get("object")
    for entry in payload.get("entry") or []:
        if kind == "whatsapp_business_account":
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                phone_id = str((value.get("metadata") or {}).get("phone_number_id") or "")
                if change.get("field") == "messages" and phone_id:
                    pieces.append(("whatsapp", phone_id, value))
        elif kind in ("page", "instagram"):
            account_id = str(entry.get("id") or "")
            if account_id and entry.get("messaging"):
                pieces.append(("messenger" if kind == "page" else "instagram", account_id, entry))
    return pieces


def _error_text(data: dict) -> tuple[str, int]:
    error = (data or {}).get("error") or {}
    code = int(error.get("code") or 0)
    details = (error.get("error_data") or {}).get("details") or error.get("message") or ""
    return str(details)[:400], code


class GraphAdapter(ChannelAdapter):
    """What WhatsApp, Messenger and Instagram share: calls to the Graph API with the channel's token."""

    @property
    def token(self) -> str:
        return self.channel.credential("access_token")

    def _request(self, method: str, path: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"}
        with http.client() as client:
            response = client.request(method, graph_url(path), headers=headers, **kwargs)
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400 or "error" in data:
            text, code = _error_text(data)
            if code in AUTH_CODES:
                from apps.channels.services import mark_channel_error

                mark_channel_error(self.channel, text or _("Meta refused the access token."))
            retry = code in RETRY_CODES or response.status_code == 429 or response.status_code >= 500
            raise SendError(text or _("Meta refused the request."), retry=retry)
        return data

    def get(self, path: str, **params) -> dict:
        return self._request("GET", path, params=params)

    def post(self, path: str, **kwargs) -> dict:
        return self._request("POST", path, **kwargs)

    def download_url(self, url: str, *, auth: bool) -> tuple[bytes, str]:
        headers = {"Authorization": f"Bearer {self.token}"} if auth else {}
        with http.client(follow_redirects=True) as client:
            response = client.get(url, headers=headers)
            response.raise_for_status()
            return response.content, response.headers.get("content-type", "").split(";")[0]


# --- WhatsApp -------------------------------------------------------------------------------------
class WhatsAppAdapter(GraphAdapter):
    type = "whatsapp"
    label = "WhatsApp"
    window_hours = 24
    can_start = True  # with a template
    supports_templates = True
    max_attachment_mb = 16

    @property
    def phone_number_id(self) -> str:
        return self.channel.external_id

    def parse_webhook(self, value: dict) -> ParsedEvents:
        events = ParsedEvents()
        names = {
            c.get("wa_id"): (c.get("profile") or {}).get("name", "") for c in value.get("contacts") or []
        }
        for item in value.get("messages") or []:
            wa_id = str(item.get("from") or "")
            if not wa_id:
                continue
            kind, body, attachments, payload = self._content(item)
            if item.get("context", {}).get("id"):
                payload["reply_to"] = item["context"]["id"]
            events.messages.append(
                InboundMessage(
                    identity_type="whatsapp",
                    external_user_id="+" + wa_id.lstrip("+"),
                    phone="+" + wa_id.lstrip("+"),
                    name=names.get(wa_id, ""),
                    provider_message_id=str(item.get("id") or ""),
                    kind=kind,
                    body=body,
                    attachments=attachments,
                    payload=payload,
                    timestamp=from_timestamp(item.get("timestamp")),
                )
            )
        for status in value.get("statuses") or []:
            errors = status.get("errors") or []
            error = ""
            if errors:
                first = errors[0]
                error = str((first.get("error_data") or {}).get("details") or first.get("title") or "")[:400]
            events.statuses.append(
                StatusUpdate(
                    provider_message_id=str(status.get("id") or ""),
                    status=str(status.get("status") or ""),
                    error=error,
                    timestamp=from_timestamp(status.get("timestamp")),
                )
            )
        return events

    def _content(self, item: dict) -> tuple[str, str, list, dict]:
        kind = item.get("type") or "text"
        payload: dict = {}
        if kind == "text":
            return "text", (item.get("text") or {}).get("body", ""), [], payload
        if kind in ("image", "audio", "video", "document", "sticker"):
            media = item.get(kind) or {}
            mime = media.get("mime_type", "")
            name = media.get("filename") or f"{kind}{mimetypes.guess_extension(mime.split(';')[0]) or ''}"
            attachment = InboundAttachment(
                kind=kind_for_mime(mime) if kind in ("document", "sticker") else kind,
                mime_type=mime.split(";")[0],
                name=name,
                external_ref=str(media.get("id") or ""),
            )
            message_kind = {"document": "file", "sticker": "image"}.get(kind, kind)
            return message_kind, media.get("caption", ""), [attachment], payload
        if kind == "location":
            loc = item.get("location") or {}
            payload["location"] = {k: loc.get(k) for k in ("latitude", "longitude", "name", "address")}
            text = " · ".join(str(loc.get(k)) for k in ("name", "address") if loc.get(k))
            return "location", text, [], payload
        if kind == "button":
            return "text", (item.get("button") or {}).get("text", ""), [], payload
        if kind == "interactive":
            reply = (item.get("interactive") or {}).get("button_reply") or (
                item.get("interactive") or {}
            ).get("list_reply")
            return "text", (reply or {}).get("title", ""), [], payload
        if kind == "reaction":
            reaction = item.get("reaction") or {}
            payload["reaction"] = reaction
            return "text", reaction.get("emoji", ""), [], payload
        if kind == "contacts":
            people = item.get("contacts") or []
            lines = []
            for person in people:
                name = (person.get("name") or {}).get("formatted_name", "")
                phones = ", ".join(p.get("phone", "") for p in person.get("phones") or [])
                lines.append(f"{name} {phones}".strip())
            return "text", "\n".join(lines), [], payload
        payload["unsupported"] = kind
        return "text", _("(A message type the inbox cannot show yet: %(type)s)") % {"type": kind}, [], payload

    def send(self, message) -> SendResult:
        to = message.conversation.identity.external_id.lstrip("+") if message.conversation.identity else ""
        if not to:
            raise SendError(_("This contact has no WhatsApp number."))
        base = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to}
        template = (message.payload or {}).get("template")
        if template:
            message_id = self.send_template(
                to, template["name"], template["language"], template.get("variables") or []
            )
            return SendResult(provider_message_id=message_id)
        attachments = [a for a in message.attachments.all() if a.file]
        if not attachments:
            data = self.post(
                f"{self.phone_number_id}/messages",
                json={**base, "type": "text", "text": {"preview_url": True, "body": message.body}},
            )
            return SendResult(provider_message_id=self._message_id(data))
        ids = []
        for index, attachment in enumerate(attachments):
            media_id = self._upload(attachment)
            kind = {"image": "image", "audio": "audio", "video": "video"}.get(
                kind_for_mime(attachment.mime_type), "document"
            )
            media = {"id": media_id}
            if kind == "document":
                media["filename"] = attachment.original_name
            if index == 0 and message.body and kind != "audio":
                media["caption"] = message.body
            data = self.post(f"{self.phone_number_id}/messages", json={**base, "type": kind, kind: media})
            ids.append(self._message_id(data))
        return SendResult(provider_message_id=ids[0], payload={"extra_ids": ids[1:]} if len(ids) > 1 else {})

    def send_template(self, to: str, name: str, language: str, variables=()) -> str:
        """An approved template to a number (replies, campaigns). Returns the WhatsApp message id."""
        body = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to.lstrip("+"),
            "type": "template",
            "template": {"name": name, "language": {"code": language}},
        }
        if variables:
            body["template"]["components"] = [
                {"type": "body", "parameters": [{"type": "text", "text": str(v)} for v in variables]}
            ]
        data = self.post(f"{self.phone_number_id}/messages", json=body)
        return self._message_id(data)

    def _upload(self, attachment) -> str:
        with attachment.file.open("rb") as handle:
            content = handle.read()
        data = self.post(
            f"{self.phone_number_id}/media",
            data={"messaging_product": "whatsapp", "type": attachment.mime_type},
            files={"file": (attachment.original_name, content, attachment.mime_type)},
        )
        return str(data.get("id") or "")

    @staticmethod
    def _message_id(data: dict) -> str:
        messages = data.get("messages") or [{}]
        return str(messages[0].get("id") or "")

    def mark_read(self, message) -> None:
        if message.provider_message_id:
            self.post(
                f"{self.phone_number_id}/messages",
                json={
                    "messaging_product": "whatsapp",
                    "status": "read",
                    "message_id": message.provider_message_id,
                },
            )

    def download_media(self, attachment) -> tuple[bytes, str, str]:
        info = self.get(attachment.external_ref)
        content, mime = self.download_url(info.get("url", ""), auth=True)
        return content, info.get("mime_type") or mime, attachment.original_name

    def sync_templates(self) -> int:
        """Copy the account's message templates from Meta. Returns how many there are now."""
        from apps.channels.models import MessageTemplate

        waba = self.channel.credential("waba_id")
        if not waba:
            raise ConnectError(_("Enter the WhatsApp Business account ID first."))
        found = []
        params = {"fields": "id,name,language,status,category,components", "limit": 200}
        path = f"{waba}/message_templates"
        for _page in range(20):
            data = self.get(path, **params)
            found += data.get("data") or []
            after = ((data.get("paging") or {}).get("cursors") or {}).get("after")
            if not (data.get("paging") or {}).get("next") or not after:
                break
            params["after"] = after
        now = timezone.now()
        keep = []
        for item in found:
            body = next(
                (
                    c.get("text", "")
                    for c in item.get("components") or []
                    if str(c.get("type")).upper() == "BODY"
                ),
                "",
            )
            status = str(item.get("status") or "").lower()
            template, _created = MessageTemplate.objects.update_or_create(
                company_id=self.channel.company_id,
                channel_account=self.channel,
                name=item.get("name", "")[:512],
                language=item.get("language", "")[:20],
                defaults={
                    "category": str(item.get("category") or "")[:30],
                    "status": status
                    if status in MessageTemplate.Status.values
                    else MessageTemplate.Status.PENDING,
                    "body": body,
                    "components": item.get("components") or [],
                    "external_id": str(item.get("id") or ""),
                    "synced_at": now,
                },
            )
            keep.append(template.pk)
        self.channel.templates.exclude(pk__in=keep).delete()
        return len(keep)

    def test_connection(self) -> tuple[bool, str]:
        try:
            data = self.get(self.phone_number_id, fields="display_phone_number,verified_name,quality_rating")
        except SendError as exc:
            return False, exc.reason
        settings_ = dict(self.channel.settings or {})
        settings_.update(
            {
                "display_phone_number": data.get("display_phone_number", ""),
                "verified_name": data.get("verified_name", ""),
                "quality_rating": data.get("quality_rating", ""),
            }
        )
        self.channel.settings = settings_
        waba = self.channel.credential("waba_id")
        if waba:
            try:  # make sure Meta sends this account's webhooks to our app
                self.post(f"{waba}/subscribed_apps")
            except SendError as exc:
                return False, exc.reason
        return True, _("Connected: %(number)s %(name)s") % {
            "number": data.get("display_phone_number", ""),
            "name": data.get("verified_name", ""),
        }


# --- Messenger and Instagram ----------------------------------------------------------------------
class MessengerAdapter(GraphAdapter):
    type = "messenger"
    label = "Messenger"
    can_start = False
    max_attachment_mb = 25
    identity = "messenger"

    @property
    def window_hours(self) -> int:  # type: ignore[override]
        return 168 if self.channel.setting("human_agent") else 24

    def parse_webhook(self, entry: dict) -> ParsedEvents:
        events = ParsedEvents()
        account_id = str(entry.get("id") or "")
        app = meta_app.for_company(self.channel.company)
        own_app = app.app_id if app else ""
        for item in entry.get("messaging") or []:
            sender = str((item.get("sender") or {}).get("id") or "")
            recipient = str((item.get("recipient") or {}).get("id") or "")
            stamp = from_timestamp(item.get("timestamp"))
            if "message" in item:
                msg = item["message"] or {}
                if msg.get("is_deleted"):
                    continue
                echo = bool(msg.get("is_echo"))
                if echo and own_app and str(msg.get("app_id") or "") == own_app:
                    continue  # our own reply, sent through the API: it is saved already
                customer = recipient if echo else sender
                if not customer or (customer == account_id and not echo):
                    continue
                attachments = []
                kind = "text"
                for att in msg.get("attachments") or []:
                    att_type = att.get("type", "file")
                    url = (att.get("payload") or {}).get("url", "")
                    if not url:
                        continue
                    kind = {"image": "image", "audio": "audio", "video": "video"}.get(att_type, "file")
                    attachments.append(
                        InboundAttachment(kind=kind, name=f"{att_type}", external_ref=url, mime_type="")
                    )
                events.messages.append(
                    InboundMessage(
                        identity_type=self.identity,
                        external_user_id=customer,
                        provider_message_id=str(msg.get("mid") or ""),
                        kind=kind if attachments and not msg.get("text") else "text",
                        body=msg.get("text", ""),
                        attachments=attachments,
                        timestamp=stamp,
                        echo=echo,
                        payload={"reply_to": (msg.get("reply_to") or {}).get("mid")}
                        if msg.get("reply_to")
                        else {},
                    )
                )
            elif "postback" in item:
                events.messages.append(
                    InboundMessage(
                        identity_type=self.identity,
                        external_user_id=sender,
                        provider_message_id=f"postback:{sender}:{item.get('timestamp')}",
                        body=(item.get("postback") or {}).get("title", ""),
                        timestamp=stamp,
                    )
                )
            elif "delivery" in item:
                for mid in (item.get("delivery") or {}).get("mids") or []:
                    events.statuses.append(
                        StatusUpdate(provider_message_id=mid, status="delivered", timestamp=stamp)
                    )
                watermark = from_timestamp((item.get("delivery") or {}).get("watermark"))
                if watermark:
                    events.statuses.append(
                        StatusUpdate(
                            provider_message_id="*" + sender, status="delivered", timestamp=watermark
                        )
                    )
            elif "read" in item:
                watermark = from_timestamp((item.get("read") or {}).get("watermark")) or stamp
                events.statuses.append(
                    StatusUpdate(provider_message_id="*" + sender, status="read", timestamp=watermark)
                )
        return events

    def profile_name(self, user_id: str) -> str:
        try:
            data = self.get(
                user_id, fields="first_name,last_name" if self.type == "messenger" else "name,username"
            )
        except SendError:
            return ""
        if self.type == "messenger":
            return " ".join(p for p in (data.get("first_name"), data.get("last_name")) if p)
        return data.get("name") or data.get("username") or ""

    def send(self, message) -> SendResult:
        recipient = message.conversation.identity.external_id if message.conversation.identity else ""
        if not recipient:
            raise SendError(_("This contact cannot be reached on %(channel)s.") % {"channel": self.label})
        last = message.conversation.last_inbound_at
        # After 24 hours only the "human agent" tag may be used (up to 7 days, see window_hours).
        tagged = not (last and last + dt.timedelta(hours=24) > timezone.now())
        base = {"recipient": json.dumps({"id": recipient})}
        if tagged:
            base.update({"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"})
        else:
            base["messaging_type"] = "RESPONSE"
        ids = []
        for attachment in [a for a in message.attachments.all() if a.file]:
            kind = {"image": "image", "audio": "audio", "video": "video"}.get(
                kind_for_mime(attachment.mime_type), "file"
            )
            with attachment.file.open("rb") as handle:
                content = handle.read()
            data = self.post(
                "me/messages",
                data={
                    **base,
                    "message": json.dumps({"attachment": {"type": kind, "payload": {"is_reusable": False}}}),
                },
                files={"filedata": (attachment.original_name, content, attachment.mime_type)},
            )
            ids.append(str(data.get("message_id") or ""))
        if message.body:
            data = self.post("me/messages", data={**base, "message": json.dumps({"text": message.body})})
            ids.append(str(data.get("message_id") or ""))
        if not ids:
            raise SendError(_("The message is empty."))
        return SendResult(
            provider_message_id=ids[-1], payload={"extra_ids": ids[:-1]} if len(ids) > 1 else {}
        )

    def download_media(self, attachment) -> tuple[bytes, str, str]:
        content, mime = self.download_url(attachment.external_ref, auth=False)
        extension = mimetypes.guess_extension(mime or "") or ""
        name = (
            attachment.original_name
            if "." in attachment.original_name
            else f"{attachment.original_name}{extension}"
        )
        return content, mime, name

    def test_connection(self) -> tuple[bool, str]:
        try:
            data = self.get("me", fields="id,name")
        except SendError as exc:
            return False, exc.reason
        if self.type == "messenger" and str(data.get("id")) != self.channel.external_id:
            return False, _("This token belongs to another page (%(name)s).") % {"name": data.get("name", "")}
        if self.type == "messenger":
            try:  # ask Meta to send this page's messages to our webhook
                self.post(
                    "me/subscribed_apps",
                    params={
                        "subscribed_fields": (
                            "messages,message_deliveries,message_reads,message_echoes,messaging_postbacks"
                        )
                    },
                )
            except SendError as exc:
                return False, exc.reason
        settings_ = dict(self.channel.settings or {})
        settings_["page_name"] = data.get("name", "")
        self.channel.settings = settings_
        return True, _("Connected: %(name)s") % {"name": data.get("name", "")}


class InstagramAdapter(MessengerAdapter):
    type = "instagram"
    label = "Instagram"
    identity = "instagram"
    max_attachment_mb = 8

    def test_connection(self) -> tuple[bool, str]:
        try:
            data = self.get(self.channel.external_id, fields="id,username,name")
        except SendError as exc:
            return False, exc.reason
        settings_ = dict(self.channel.settings or {})
        settings_["username"] = data.get("username", "")
        self.channel.settings = settings_
        return True, _("Connected: @%(name)s") % {"name": data.get("username", "")}
