"""Website chat: our own widget. Messages go to the visitor's open widget over WebSocket at once.

Ticks: sent = handed to the visitor's socket group; delivered = the widget confirmed it; read = the
visitor had the chat open and looked at it.
"""

from __future__ import annotations

from django.utils.translation import gettext as _

from .base import ChannelAdapter, SendError, SendResult


class WebchatAdapter(ChannelAdapter):
    type = "webchat"
    label = "Website chat"
    can_start = False
    max_attachment_mb = 10

    def send(self, message) -> SendResult:
        from apps.channels import widget

        if message.conversation.visitor_id is None:
            raise SendError(_("This conversation has no website visitor."))
        widget.push_message(message)
        return SendResult(provider_message_id="")
