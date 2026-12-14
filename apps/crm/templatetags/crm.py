"""Template helpers of the CRM pages: {% load crm %}."""

from django import template
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy

from apps.crm.models import Activity, Contact, Task

register = template.Library()

STAGE_COLORS = {"lead": "azure", "prospect": "orange", "customer": "green", "inactive": "secondary"}
PRIORITY_COLORS = {"high": "red", "normal": "blue", "low": "secondary"}
ACTIVITY_ICONS = {
    "note": ("ti-note", "yellow"),
    "call": ("ti-phone", "green"),
    "meeting": ("ti-users", "purple"),
    "email": ("ti-mail", "blue"),
    "task": ("ti-checkbox", "cyan"),
    "system": ("ti-bolt", "secondary"),
}


@register.filter
def stage_label(code: str) -> str:
    return str(dict(Contact.Stage.choices).get(code, code or ""))


@register.filter
def stage_color(code: str) -> str:
    return STAGE_COLORS.get(code, "secondary")


@register.filter
def priority_color(code: str) -> str:
    return PRIORITY_COLORS.get(code, "secondary")


@register.filter
def priority_label(code: str) -> str:
    return str(dict(Task.Priority.choices).get(code, code or ""))


def _icon(activity: Activity) -> tuple[str, str]:
    event = (activity.data or {}).get("event", "")
    if event in EVENT_ICONS:
        return EVENT_ICONS[event]
    return ACTIVITY_ICONS.get(activity.kind, ACTIVITY_ICONS["system"])


@register.filter
def activity_icon(activity: Activity) -> str:
    return _icon(activity)[0]


@register.filter
def activity_color(activity: Activity) -> str:
    return _icon(activity)[1]


@register.filter
def activity_title(activity: Activity) -> str:
    """The headline of a timeline line, in the reader's language."""
    data = activity.data or {}
    event = data.get("event", "")
    if event == "contact_created":
        return _("Contact created")
    if event == "account_created":
        return _("Account created")
    if event == "stage_changed":
        return _("Stage: %(old)s → %(new)s") % {
            "old": stage_label(data.get("old")),
            "new": stage_label(data.get("new")),
        }
    if event == "owner_changed":
        return _("Owner: %(old)s → %(new)s") % {
            "old": data.get("old") or _("nobody"),
            "new": data.get("new") or _("nobody"),
        }
    if event == "merged":
        return _("Merged with %(names)s") % {"names": ", ".join(data.get("names") or [])}
    if event == "task_created":
        return _("Task added: %(title)s") % {"title": data.get("title", "")}
    if event == "task_done":
        return _("Task done: %(title)s") % {"title": data.get("title", "")}
    if event == "task_reopened":
        return _("Task opened again: %(title)s") % {"title": data.get("title", "")}
    title = _deal_or_ticket_title(event, data)
    if title:
        return title
    if activity.kind == Activity.Kind.CALL:
        minutes = data.get("minutes")
        text = _("Call from them") if data.get("direction") == "in" else _("Call to them")
        return f"{text} · {minutes} min" if minutes else text
    if activity.kind == Activity.Kind.MEETING:
        minutes = data.get("minutes")
        return f"{_('Meeting')} · {minutes} min" if minutes else _("Meeting")
    return str(activity.get_kind_display())


TICKET_STATUSES = {
    "open": _lazy("Open"),
    "pending": _lazy("Waiting for the customer"),
    "resolved": _lazy("Solved"),
    "closed": _lazy("Closed"),
}
TICKET_PRIORITIES = {
    "low": _lazy("Low"),
    "normal": _lazy("Normal"),
    "high": _lazy("High"),
    "urgent": _lazy("Urgent"),
}
CHANNELS = {"sms": "SMS", "whatsapp": "WhatsApp", "email": _lazy("email")}


def _deal_or_ticket_title(event: str, data: dict) -> str:
    """Headlines of the sales, helpdesk and campaign events ("" for other events)."""
    code = data.get("code", "")
    if event == "deal_created":
        return _("Deal added: %(title)s") % {"title": data.get("title", "")}
    if event == "deal_stage":
        return _("%(title)s: %(old)s → %(new)s") % {
            "title": data.get("title", ""),
            "old": data.get("old", ""),
            "new": data.get("new", ""),
        }
    if event == "deal_won":
        return _("Deal won: %(title)s") % {"title": data.get("title", "")}
    if event == "deal_lost":
        text = _("Deal lost: %(title)s") % {"title": data.get("title", "")}
        return f"{text} ({data['reason']})" if data.get("reason") else text
    if event == "ticket_created":
        return _("Ticket %(code)s opened: %(subject)s") % {"code": code, "subject": data.get("subject", "")}
    if event == "ticket_status":
        return _("%(code)s: %(old)s → %(new)s") % {
            "code": code,
            "old": TICKET_STATUSES.get(data.get("old"), data.get("old", "")),
            "new": TICKET_STATUSES.get(data.get("new"), data.get("new", "")),
        }
    if event == "ticket_priority":
        return _("%(code)s: priority %(old)s → %(new)s") % {
            "code": code,
            "old": TICKET_PRIORITIES.get(data.get("old"), data.get("old", "")),
            "new": TICKET_PRIORITIES.get(data.get("new"), data.get("new", "")),
        }
    if event == "ticket_category":
        return _("%(code)s: category %(name)s") % {"code": code, "name": data.get("new") or _("none")}
    if event == "ticket_assigned":
        return _("%(code)s: handled by %(name)s") % {"code": code, "name": data.get("name") or _("nobody")}
    if event == "ticket_team":
        return _("%(code)s: team %(name)s") % {"code": code, "name": data.get("name") or _("none")}
    if event == "sla_breached":
        if data.get("which") == "first":
            return _("%(code)s: first answer time missed") % {"code": code}
        return _("%(code)s: solve time missed") % {"code": code}
    if event == "csat":
        return _("%(code)s: rated %(n)s of 5") % {"code": code, "n": data.get("rating", "")}
    if event == "opted_out":
        return _("No more %(channel)s campaigns") % {
            "channel": CHANNELS.get(data.get("channel"), data.get("channel", ""))
        }
    if event == "opted_in":
        return _("%(channel)s campaigns allowed again") % {
            "channel": CHANNELS.get(data.get("channel"), data.get("channel", ""))
        }
    return ""


EVENT_ICONS = {
    "deal_created": ("ti-briefcase", "blue"),
    "deal_stage": ("ti-arrow-right", "azure"),
    "deal_won": ("ti-trophy", "green"),
    "deal_lost": ("ti-thumb-down", "red"),
    "ticket_created": ("ti-ticket", "orange"),
    "ticket_status": ("ti-ticket", "secondary"),
    "sla_breached": ("ti-alarm", "red"),
    "csat": ("ti-star", "yellow"),
    "opted_out": ("ti-bell-off", "red"),
    "opted_in": ("ti-bell", "green"),
}


@register.filter
def field_value(value):
    if value is True:
        return _("Yes")
    if value is False:
        return _("No")
    return "—" if value in (None, "") else value


@register.filter
def get_item(mapping, key):
    return (mapping or {}).get(key)


@register.filter
def ago(value) -> str:
    """'just now' under a minute, else '5 minutes ago'."""
    if not value:
        return ""
    from django.utils import timezone
    from django.utils.timesince import timesince

    if (timezone.now() - value).total_seconds() < 60:
        return _("just now")
    return _("%(time)s ago") % {"time": timesince(value)}
