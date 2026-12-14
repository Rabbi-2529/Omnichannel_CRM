"""Telegram bot (Bot API). Connect with the token from @BotFather; we set the bot's webhook to
/webhooks/telegram/<channel>/ with a secret token Telegram sends back in every call.
Only private chats with the bot are taken into the inbox (groups are ignored).
"""

from __future__ import annotations

import contextlib

from django.conf import settings
from django.urls import reverse
from django.utils.translation import gettext as _

from .. import http
from .base import (
    ChannelAdapter,
    ConnectError,
    InboundAttachment,
    InboundMessage,
    ParsedEvents,
    SendError,
    SendResult,
    from_timestamp,
    kind_for_mime,
)


class TelegramAdapter(ChannelAdapter):
    type = "telegram"
    label = "Telegram"
    can_start = False
    max_attachment_mb = 50

    @property
    def token(self) -> str:
        return self.channel.credential("bot_token")

    def _api(self, method: str, **kwargs) -> dict:
        url = f"{settings.TELEGRAM_API_URL.rstrip('/')}/bot{self.token}/{method}"
        try:
            with http.client() as client:
                response = client.post(url, **kwargs)
        except Exception as exc:  # noqa: BLE001
            raise SendError(_("Telegram could not be reached."), retry=http.is_retryable(exc)) from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        if not data.get("ok"):
            description = str(data.get("description") or _("Telegram refused the request."))[:400]
            code = int(data.get("error_code") or response.status_code or 0)
            if code == 401:
                from apps.channels.services import mark_channel_error

                mark_channel_error(self.channel, description)
            raise SendError(description, retry=code == 429 or code >= 500)
        return data.get("result")

    # --- receiving ---------------------------------------------------------------------------
    def parse_webhook(self, update: dict) -> ParsedEvents:
        events = ParsedEvents()
        msg = update.get("message") or update.get("edited_message")
        if not msg or (msg.get("chat") or {}).get("type") != "private":
            return events
        person = msg.get("from") or {}
        if person.get("is_bot"):
            return events
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        name = " ".join(p for p in (person.get("first_name"), person.get("last_name")) if p) or person.get(
            "username", ""
        )
        kind, attachments, payload = "text", [], {}
        body = msg.get("text") or msg.get("caption") or ""
        if msg.get("photo"):
            biggest = max(msg["photo"], key=lambda p: p.get("file_size") or p.get("width", 0))
            kind = "image"
            attachments.append(
                InboundAttachment(
                    kind="image", mime_type="image/jpeg", name="photo.jpg", external_ref=biggest["file_id"]
                )
            )
        else:
            for key, default_kind, default_name in (
                ("document", "file", "file"),
                ("voice", "audio", "voice.ogg"),
                ("audio", "audio", "audio"),
                ("video", "video", "video.mp4"),
                ("video_note", "video", "video.mp4"),
                ("animation", "video", "animation.mp4"),
                ("sticker", "image", "sticker.webp"),
            ):
                item = msg.get(key)
                if item:
                    mime = item.get("mime_type") or ("image/webp" if key == "sticker" else "")
                    kind = kind_for_mime(mime) if mime else default_kind
                    attachments.append(
                        InboundAttachment(
                            kind=kind,
                            mime_type=mime,
                            name=item.get("file_name") or default_name,
                            external_ref=item["file_id"],
                        )
                    )
                    break
        if msg.get("location"):
            kind = "location"
            payload["location"] = msg["location"]
        if msg.get("contact"):
            contact = msg["contact"]
            body = f"{contact.get('first_name', '')} {contact.get('phone_number', '')}".strip()
        if msg.get("username") or person.get("username"):
            payload["username"] = person.get("username")
        events.messages.append(
            InboundMessage(
                identity_type="telegram",
                external_user_id=chat_id,
                name=name,
                provider_message_id=f"{chat_id}:{msg.get('message_id')}"
                + (":edit" if "edited_message" in update else ""),
                kind=kind,
                body=body,
                attachments=attachments,
                payload=payload,
                timestamp=from_timestamp(msg.get("date")),
            )
        )
        return events

    def download_media(self, attachment) -> tuple[bytes, str, str]:
        info = self._api("getFile", json={"file_id": attachment.external_ref})
        url = f"{settings.TELEGRAM_API_URL.rstrip('/')}/file/bot{self.token}/{info['file_path']}"
        with http.client(follow_redirects=True) as client:
            response = client.get(url)
            response.raise_for_status()
        return (
            response.content,
            attachment.mime_type or response.headers.get("content-type", ""),
            attachment.original_name,
        )

    # --- sending -----------------------------------------------------------------------------
    def send(self, message) -> SendResult:
        chat_id = message.conversation.identity.external_id if message.conversation.identity else ""
        if not chat_id:
            raise SendError(_("This contact cannot be reached on Telegram."))
        ids = []
        attachments = [a for a in message.attachments.all() if a.file]
        for index, attachment in enumerate(attachments):
            kind = kind_for_mime(attachment.mime_type)
            method, field = {
                "image": ("sendPhoto", "photo"),
                "audio": ("sendAudio", "audio"),
                "video": ("sendVideo", "video"),
            }.get(kind, ("sendDocument", "document"))
            with attachment.file.open("rb") as handle:
                content = handle.read()
            data = {"chat_id": chat_id}
            if index == 0 and message.body:
                data["caption"] = message.body[:1024]
            result = self._api(
                method, data=data, files={field: (attachment.original_name, content, attachment.mime_type)}
            )
            ids.append(f"{chat_id}:{result.get('message_id')}")
        if message.body and not (attachments and len(message.body) <= 1024):
            result = self._api("sendMessage", json={"chat_id": chat_id, "text": message.body})
            ids.append(f"{chat_id}:{result.get('message_id')}")
        if not ids:
            raise SendError(_("The message is empty."))
        return SendResult(provider_message_id=ids[0], payload={"extra_ids": ids[1:]} if len(ids) > 1 else {})

    # --- connecting --------------------------------------------------------------------------
    def webhook_url(self) -> str:
        path = reverse("webhooks:telegram", args=[self.channel.public_id])
        return settings.SITE_URL.rstrip("/") + path

    def connect(self) -> dict:
        """Check the token and point the bot's webhook here. Returns the bot's details."""
        try:
            bot = self._api("getMe")
            self._api(
                "setWebhook",
                json={
                    "url": self.webhook_url(),
                    "secret_token": self.channel.webhook_secret,
                    "allowed_updates": ["message", "edited_message"],
                    "drop_pending_updates": False,
                },
            )
        except SendError as exc:
            raise ConnectError(exc.reason) from exc
        return bot

    def test_connection(self) -> tuple[bool, str]:
        try:
            info = self._api("getWebhookInfo")
        except SendError as exc:
            return False, exc.reason
        if info.get("url") != self.webhook_url():
            try:
                self.connect()
            except ConnectError as exc:
                return False, str(exc)
            return True, _("Connected. The bot's webhook was set again.")
        if info.get("last_error_message"):
            return False, _("Telegram reports: %(error)s") % {"error": info["last_error_message"]}
        return True, _("Connected: @%(name)s") % {"name": self.channel.setting("username", "")}

    def on_disconnect(self) -> None:
        with contextlib.suppress(SendError):
            self._api("deleteWebhook", json={"drop_pending_updates": False})
