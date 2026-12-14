from django import template
from django.utils.translation import gettext as _

register = template.Library()

STATUS_COLORS = {"open": "blue", "pending": "yellow", "resolved": "green", "closed": "secondary"}
SLA = {
    "met": ("green", "ti-circle-check"),
    "breached": ("red", "ti-alarm"),
    "paused": ("secondary", "ti-player-pause"),
    "due_soon": ("orange", "ti-hourglass-high"),
    "on_track": ("azure", "ti-clock"),
    "none": ("secondary", "ti-minus"),
}


@register.filter
def ticket_status_color(status: str) -> str:
    return STATUS_COLORS.get(status, "secondary")


@register.filter
def sla_color(state: str) -> str:
    return SLA.get(state, SLA["none"])[0]


@register.filter
def sla_icon(state: str) -> str:
    return SLA.get(state, SLA["none"])[1]


@register.filter
def sla_text(state: str) -> str:
    return {
        "met": _("Met"),
        "breached": _("Missed"),
        "paused": _("Paused"),
        "due_soon": _("Due soon"),
        "on_track": _("On time"),
        "none": _("No target"),
    }.get(state, "")


@register.filter
def sla_state(ticket, which: str) -> str:
    return ticket.sla_state(which)


@register.filter
def stars(rating) -> str:
    try:
        rating = int(rating)
    except (TypeError, ValueError):
        return ""
    return "★" * rating + "☆" * (5 - rating)
