import datetime as dt
from decimal import Decimal

from django import template
from django.utils import formats
from django.utils.translation import gettext as _

from apps.inbox.templatetags.inbox import duration
from apps.sales.templatetags.sales import money

register = template.Library()


@register.filter
def cell(value, kind="int") -> str:
    """A number of a report as people read it: 1,284 · 87% · 12 minutes · ৳12,500 · 4.25 · 3 Dec 2026."""
    if value is None or value == "":
        return "–"
    if kind == "text":
        return str(value)
    if kind == "date" and isinstance(value, dt.date):
        return formats.date_format(value, "j M Y")
    if kind == "duration":
        return duration(value)
    if kind == "money":
        return money(value)
    if kind == "pct":
        return f"{float(value):.0f}%"
    if kind == "rating":
        return f"{float(value):.2f}"
    if isinstance(value, (int, Decimal)) or (isinstance(value, float) and value.is_integer()):
        return f"{int(value):,}"
    if isinstance(value, float):
        return f"{value:,.1f}"
    return str(value)


@register.inclusion_tag("reports/partials/delta.html")
def delta(item):
    """Change against the previous period of the same length, colored by whether it is good."""
    value = item.delta
    if value is None:
        return {"show": False}
    rounded = round(value) if abs(value) >= 1 or value == 0 else round(value, 1)
    if rounded == 0:
        state = "same"
    elif not item.good:
        state = "neutral"
    else:
        state = "good" if (rounded > 0) == (item.good == "up") else "bad"
    sign = "+" if rounded > 0 else ("−" if rounded < 0 else "±")
    unit = _("pts") if item.delta_unit == "pts" else "%"
    text = f"{sign}{abs(rounded):g}{'' if unit == '%' else ' '}{unit}"
    labels = {
        "good": _("Better than the previous period"),
        "bad": _("Worse than the previous period"),
        "neutral": _("Change from the previous period"),
        "same": _("Same as the previous period"),
    }
    icon = {"same": "ti-minus"}.get(state, "ti-trending-up" if rounded > 0 else "ti-trending-down")
    return {"show": True, "text": text, "state": state, "icon": icon, "label": labels[state]}


@register.filter
def bar_rows(chart):
    """(label, value, width in %) for a bar chart; the longest bar is 100%."""
    values = [float(v or 0) for _l, v in chart.items]
    top = max(values) if values else 0
    return [(label, value, (float(value or 0) * 100 / top) if top else 0) for label, value in chart.items]


@register.filter
def sort_value(value) -> str:
    """What a sortable table sorts by (numbers as numbers, days as 2026-12-31)."""
    if value is None:
        return ""
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        return repr(float(value))
    return str(value)


@register.filter
def limit_of(company, name: str):
    """A company's limit of its plan (with root's own limits for that company)."""
    return company.limit(name)
