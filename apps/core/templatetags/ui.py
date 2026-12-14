from django import forms, template

register = template.Library()


@register.filter
def bs(field):
    """Render a form field with the right Bootstrap / Tabler class: {{ field|bs }}"""
    widget = field.field.widget
    if isinstance(widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple, forms.RadioSelect)):
        css = "form-check-input"
    elif isinstance(widget, forms.Select):
        css = "form-select"
    else:
        css = "form-control"
    existing = widget.attrs.get("class", "")
    if css not in existing.split():
        existing = f"{existing} {css}".strip()
    if field.errors:
        existing += " is-invalid"
    return field.as_widget(attrs={"class": existing})


AVATAR_COLORS = (
    "blue",
    "azure",
    "indigo",
    "purple",
    "pink",
    "red",
    "orange",
    "lime",
    "green",
    "teal",
    "cyan",
)


@register.filter
def avatar_color(obj) -> str:
    """A soft background for an initials avatar that stays the same for each person or company."""
    key = getattr(obj, "pk", None) or 0
    return f"bg-{AVATAR_COLORS[key % len(AVATAR_COLORS)]}-lt"


@register.filter
def initials(name) -> str:
    """'Demo Trading Ltd' -> 'DT'"""
    parts = [p for p in str(name or "").split() if p[:1].isalnum()]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


@register.filter
def audit_label(action: str) -> str:
    from apps.core.audit import ACTION_LABELS

    return str(ACTION_LABELS.get(action, action))


@register.filter
def audit_icon(action: str) -> str:
    """A Tabler icon and color for an audit action, e.g. "ti-building text-azure"."""
    prefix = action.split(".", 1)[0]
    if action.startswith("company.status.suspended") or action.endswith(("deleted", "purged", "deactivated")):
        return "ti-alert-triangle text-red"
    if prefix == "impersonation":
        return "ti-user-shield text-orange"
    return {
        "company": "ti-building text-azure",
        "plan": "ti-package text-purple",
        "billing": "ti-receipt text-green",
        "user": "ti-user text-green",
        "root_user": "ti-shield-lock text-indigo",
        "root_role": "ti-shield-lock text-indigo",
        "settings": "ti-settings text-secondary",
        "system": "ti-heartbeat text-pink",
        "feedback": "ti-bug text-orange",
        "pilot": "ti-flag text-teal",
    }.get(prefix, "ti-point text-secondary")


@register.filter
def pretty_json(value) -> str:
    import json

    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True, default=str)


@register.simple_tag
def ui_i18n():
    """Texts for DataTables and the Select2 language, for static/js/ui.js."""
    from django.utils.html import json_script
    from django.utils.translation import get_language
    from django.utils.translation import gettext as _

    data = {
        "language": "bn" if (get_language() or "").startswith("bn") else "en",
        "datepicker": {"today": _("Today"), "now": _("Now"), "clear": _("Clear")},
        "datatables": {
            "emptyTable": _("Nothing here yet."),
            "zeroRecords": _("Nothing matches."),
            "info": _("_START_–_END_ of _TOTAL_"),
            "infoEmpty": _("0 of 0"),
            "infoFiltered": _("(from _MAX_)"),
            "lengthMenu": _("_MENU_ per page"),
            "loadingRecords": _("Loading…"),
            "processing": _("Loading…"),
            "search": "",
            "searchPlaceholder": _("Search"),
            "aria": {
                "orderable": _("Sort by this column"),
                "orderableReverse": _("Sort the other way"),
                "paginate": {
                    "first": _("First page"),
                    "previous": _("Previous page"),
                    "next": _("Next page"),
                    "last": _("Last page"),
                },
            },
        },
    }
    return json_script(data, "crm-ui-i18n")
