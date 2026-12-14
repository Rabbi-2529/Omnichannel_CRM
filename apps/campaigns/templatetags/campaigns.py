from django import template

register = template.Library()

STATUS_COLORS = {
    "draft": "secondary",
    "scheduled": "purple",
    "preparing": "azure",
    "running": "blue",
    "paused": "yellow",
    "done": "green",
    "cancelled": "red",
}
RECIPIENT_COLORS = {
    "pending": "secondary",
    "sending": "azure",
    "sent": "blue",
    "delivered": "green",
    "read": "teal",
    "failed": "red",
    "skipped": "orange",
}
CHANNEL_ICONS = {"sms": "ti-message-2", "whatsapp": "ti-brand-whatsapp", "email": "ti-mail"}


@register.filter
def campaign_color(status: str) -> str:
    return STATUS_COLORS.get(status, "secondary")


@register.filter
def recipient_color(status: str) -> str:
    return RECIPIENT_COLORS.get(status, "secondary")


@register.filter
def percent(part, whole) -> int:
    try:
        return round(int(part) * 100 / int(whole)) if int(whole) else 0
    except (TypeError, ValueError):
        return 0


@register.filter
def channel_label(channel_type: str) -> str:
    from django.utils.translation import gettext as _

    return {"sms": "SMS", "whatsapp": "WhatsApp", "email": _("Email")}.get(channel_type, channel_type)
