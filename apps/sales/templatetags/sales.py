from decimal import Decimal, InvalidOperation

from django import template
from django.utils.translation import gettext as _

register = template.Library()

SYMBOLS = {"BDT": "৳", "USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}


@register.filter
def money(value, currency="BDT") -> str:
    """12500 -> "৳12,500"; 12500.5 -> "৳12,500.50"."""
    try:
        amount = Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        return str(value)
    text = f"{amount:,.0f}" if amount == amount.to_integral_value() else f"{amount:,.2f}"
    symbol = SYMBOLS.get(currency or "BDT", f"{currency} ")
    return f"{symbol}{text}"


@register.filter
def stage_kind_color(kind: str) -> str:
    return {"won": "green", "lost": "red"}.get(kind, "azure")


@register.filter
def deal_status_color(status: str) -> str:
    return {"won": "green", "lost": "red"}.get(status, "blue")


@register.simple_tag
def stage_hint(stage) -> str:
    if stage.kind == "won":
        return _("Won")
    if stage.kind == "lost":
        return _("Lost")
    return f"{stage.probability}%"
