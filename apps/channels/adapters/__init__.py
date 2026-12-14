"""One adapter per channel type. A new channel = one new adapter class added here."""

from .base import ChannelAdapter
from .email import EmailAdapter
from .meta import InstagramAdapter, MessengerAdapter, WhatsAppAdapter
from .sms import SmsAdapter
from .telegram import TelegramAdapter
from .webchat import WebchatAdapter

ADAPTERS: dict[str, type[ChannelAdapter]] = {
    cls.type: cls
    for cls in (
        WebchatAdapter,
        SmsAdapter,
        EmailAdapter,
        WhatsAppAdapter,
        MessengerAdapter,
        InstagramAdapter,
        TelegramAdapter,
    )
}


def get_adapter(channel) -> ChannelAdapter:
    return ADAPTERS[channel.type](channel)
