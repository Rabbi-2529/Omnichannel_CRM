"""What every channel adapter offers, so the inbox never cares which channel it is.

adapter = get_adapter(channel_account)
adapter.parse_webhook(event)          -> ParsedEvents(messages=[...], statuses=[...])
adapter.send(message)                 -> SendResult (or raises SendError)
adapter.can_send_free_text(conv)      -> False outside the 24-hour window (WhatsApp, Meta)
adapter.download_media(attachment)    -> (bytes, mime type, file name)
adapter.test_connection()             -> (ok, text for people)
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class SendError(Exception):
    """Sending failed. `retry` = worth trying again later (network trouble, provider busy)."""

    def __init__(self, reason: str, *, retry: bool = False, code: str = ""):
        super().__init__(reason)
        self.reason = str(reason)[:500]
        self.retry = retry
        self.code = code  # the provider's error code, when there is one


class ConnectError(Exception):
    """Connecting or testing a channel failed; the text is shown to the person connecting it."""


@dataclass
class InboundAttachment:
    kind: str = "file"  # image, audio, video, file
    mime_type: str = ""
    name: str = ""
    external_ref: str = ""  # provider media id / URL, downloaded by a background job
    content: bytes | None = None  # given inline (email)


@dataclass
class InboundMessage:
    identity_type: str  # crm.ContactIdentity.Channel value
    external_user_id: str  # phone (E.164), email, page-scoped id, chat id, visitor id
    name: str = ""
    phone: str = ""  # used to find the contact (E.164)
    email: str = ""
    provider_message_id: str = ""
    kind: str = "text"
    body: str = ""
    html: str = ""
    subject: str = ""
    payload: dict = field(default_factory=dict)
    attachments: list[InboundAttachment] = field(default_factory=list)
    timestamp: dt.datetime | None = None
    thread_refs: list[str] = field(default_factory=list)  # email: In-Reply-To + References
    echo: bool = False  # sent by the business from the provider's own app: saved as "sent"
    # Join an existing contact with the same phone / email? Not for addresses nobody checked
    # (a website visitor can type anyone's email).
    match_contact: bool = True


@dataclass
class StatusUpdate:
    provider_message_id: str
    status: str  # sent, delivered, read, failed
    error: str = ""
    timestamp: dt.datetime | None = None


@dataclass
class ParsedEvents:
    messages: list[InboundMessage] = field(default_factory=list)
    statuses: list[StatusUpdate] = field(default_factory=list)


@dataclass
class SendResult:
    provider_message_id: str = ""
    status: str = "sent"
    payload: dict = field(default_factory=dict)


class ChannelAdapter:
    type = ""
    label = ""
    # Hours after the customer's last message in which free text may be sent (None = always).
    window_hours: int | None = None
    # Can an agent write first (start a conversation)?
    can_start = False
    supports_templates = False
    supports_attachments = True
    max_attachment_mb = 10

    def __init__(self, channel):
        self.channel = channel

    # --- receiving ---------------------------------------------------------------------------
    def parse_webhook(self, event) -> ParsedEvents:
        return ParsedEvents()

    def download_media(self, attachment) -> tuple[bytes, str, str]:
        raise NotImplementedError

    # --- sending -----------------------------------------------------------------------------
    def send(self, message) -> SendResult:
        raise NotImplementedError

    def mark_read(self, message) -> None:
        """Tell the provider the customer's message was read (blue ticks). Optional."""

    def window_ends_at(self, conversation) -> dt.datetime | None:
        if self.window_hours is None or not conversation.last_inbound_at:
            return None
        return conversation.last_inbound_at + dt.timedelta(hours=self.window_hours)

    def can_send_free_text(self, conversation) -> bool:
        if self.window_hours is None:
            return True
        ends = self.window_ends_at(conversation)
        return bool(ends and ends > timezone.now())

    def window_text(self) -> str:
        return str(
            _("The customer wrote more than %(hours)s hours ago, so only an approved template can be sent.")
            % {"hours": self.window_hours}
        )

    # --- connecting --------------------------------------------------------------------------
    def test_connection(self) -> tuple[bool, str]:
        return True, str(_("Connected."))

    def on_disconnect(self) -> None:
        """Clean up at the provider when the channel is turned off (remove webhooks...). Optional."""


def from_timestamp(value) -> dt.datetime | None:
    try:
        return dt.datetime.fromtimestamp(int(value) / (1000 if int(value) > 10**11 else 1), tz=dt.UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def kind_for_mime(mime: str) -> str:
    mime = (mime or "").lower()
    for prefix in ("image", "audio", "video"):
        if mime.startswith(prefix + "/"):
            return prefix
    return "file"
