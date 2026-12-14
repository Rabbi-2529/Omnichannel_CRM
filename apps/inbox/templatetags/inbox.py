from django import template
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

from apps.channels.models import CHANNEL_COLORS, CHANNEL_ICONS

register = template.Library()

STATUS_ICONS = {
    "queued": ("ti-clock", gettext_lazy("Sending")),
    "sent": ("ti-check", gettext_lazy("Sent")),
    "delivered": ("ti-checks", gettext_lazy("Delivered")),
    "read": ("ti-checks", gettext_lazy("Read")),
    "failed": ("ti-alert-circle", gettext_lazy("Not sent")),
}


@register.filter
def channel_icon(channel_type: str) -> str:
    return CHANNEL_ICONS.get(channel_type, "ti-message")


@register.filter
def channel_color(channel_type: str) -> str:
    return CHANNEL_COLORS.get(channel_type, "secondary")


@register.filter
def status_icon(status: str) -> str:
    return STATUS_ICONS.get(status, ("", ""))[0]


@register.filter
def status_text(status: str) -> str:
    icon = STATUS_ICONS.get(status)
    return str(icon[1]) if icon else ""


@register.filter
def short_time(value) -> str:
    """14:05 today, Mon this week, 3 Dec this year, 3 Dec 2025 before."""
    if not value:
        return ""
    local = timezone.localtime(value)
    now = timezone.localtime()
    if local.date() == now.date():
        return date_format(local, "H:i")
    if (now.date() - local.date()).days < 7:
        return date_format(local, "D")
    if local.year == now.year:
        return date_format(local, "j M")
    return date_format(local, "j M Y")


@register.filter
def day_label(value) -> str:
    local = timezone.localtime(value).date()
    today = timezone.localtime().date()
    if local == today:
        return _("Today")
    if (today - local).days == 1:
        return _("Yesterday")
    return date_format(local, "l, j F Y" if local.year != today.year else "l, j F")


@register.filter
def filesize(value) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


@register.filter
def duration(seconds) -> str:
    if seconds is None:
        return "–"
    seconds = int(seconds)
    if seconds < 60:
        return ngettext("%(n)s second", "%(n)s seconds", seconds) % {"n": seconds}
    minutes = round(seconds / 60)
    if minutes < 60:
        return ngettext("%(n)s minute", "%(n)s minutes", minutes) % {"n": minutes}
    hours = seconds / 3600
    if hours < 48:
        return _("%(n)s h") % {"n": f"{hours:.1f}".rstrip("0").rstrip(".")}
    return ngettext("%(n)s day", "%(n)s days", round(hours / 24)) % {"n": round(hours / 24)}


@register.filter
def initials(name: str) -> str:
    parts = [p for p in (name or "").split() if p]
    if not parts:
        return "?"
    return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")).upper()


@register.filter
def is_online_visitor(visitor) -> bool:
    if visitor is None or not visitor.last_seen_at:
        return False
    return (timezone.now() - visitor.last_seen_at).total_seconds() < 70


@register.simple_tag
def event_text(event) -> str:
    """One line for a conversation event, in the reader's language."""
    data = event.data or {}
    who = event.user.full_name if event.user_id else _("The system")
    kind = event.kind
    if kind == "created":
        return _("Conversation started")
    if kind == "assigned":
        if data.get("to"):
            if not event.user_id:
                return _("Auto-assigned to %(name)s") % {"name": data.get("name", "")}
            if event.user_id == data.get("to"):
                return _("%(who)s took it") % {"who": who}
            return _("%(who)s assigned it to %(name)s") % {"who": who, "name": data.get("name", "")}
        return _("%(who)s took the assignment away") % {"who": who}
    if kind == "team":
        if data.get("team"):
            return _("%(who)s moved it to the team %(team)s") % {"who": who, "team": data["team"]}
        return _("%(who)s took the team away") % {"who": who}
    if kind == "status":
        status = data.get("status")
        if data.get("by_customer"):
            return _("Opened again: the customer wrote")
        if data.get("reopened"):
            return _("Opened again: the customer wrote")
        if status == "resolved":
            return _("%(who)s resolved it") % {"who": who}
        if status == "snoozed":
            return _("%(who)s snoozed it") % {"who": who}
        if status == "pending":
            return _("%(who)s set it to pending") % {"who": who}
        if not event.user_id:
            return _("Back from snooze")
        return _("%(who)s opened it again") % {"who": who}
    if kind == "priority":
        labels = {"low": _("Low"), "normal": _("Normal"), "high": _("High"), "urgent": _("Urgent")}
        return _("%(who)s set the priority to %(priority)s") % {
            "who": who,
            "priority": labels.get(data.get("priority"), data.get("priority", "")),
        }
    if kind == "tags":
        names = ", ".join(data.get("tags") or []) or _("none")
        return _("%(who)s changed the tags: %(tags)s") % {"who": who, "tags": names}
    if kind == "ticket":
        return _("%(who)s opened ticket %(code)s") % {"who": who, "code": data.get("code", "")}
    if kind == "deal":
        return _("%(who)s added the deal %(title)s") % {"who": who, "title": data.get("title", "")}
    if kind == "campaign":
        return _("Reply to the campaign %(name)s") % {"name": data.get("name", "")}
    if kind == "optout":
        if data.get("stop"):
            return _("The customer asked for no more campaigns")
        return _("The customer allowed campaigns again")
    if kind == "survey":
        return _("Rating request sent")
    if kind == "automation":
        if data.get("idle_hours"):
            return _("Resolved after %(n)s quiet hours") % {"n": data["idle_hours"]}
        if data.get("rule"):
            return _("Rule: %(name)s") % {"name": data["rule"]}
        if data.get("menu"):
            return _("The customer chose %(option)s") % {"option": data["menu"]}
        return _("Automation")
    return kind


@register.filter
def event_icon(event) -> str:
    return {
        "created": "ti-message-plus",
        "assigned": "ti-user-check",
        "team": "ti-users-group",
        "status": "ti-circle-check" if (event.data or {}).get("status") == "resolved" else "ti-refresh",
        "priority": "ti-flag",
        "tags": "ti-tags",
        "ticket": "ti-ticket",
        "deal": "ti-briefcase",
        "campaign": "ti-speakerphone",
        "optout": "ti-bell-off" if (event.data or {}).get("stop") else "ti-bell",
        "survey": "ti-star",
        "automation": "ti-robot",
    }.get(event.kind, "ti-point")
