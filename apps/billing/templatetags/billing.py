from decimal import Decimal, InvalidOperation

from django import template

from ..services import line_text

register = template.Library()


@register.filter
def taka(value) -> str:
    """1500 -> "৳1,500"; 1499.5 -> "৳1,499.50"; -200 -> "−৳200"."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return ""
    sign = "−" if amount < 0 else ""
    amount = abs(amount)
    text = f"{amount:,.0f}" if amount == amount.to_integral() else f"{amount:,.2f}"
    return f"{sign}৳{text}"


@register.filter
def invoice_line(line: dict) -> str:
    return line_text(line)


@register.filter
def money_value(line: dict) -> str:
    return line.get("amount", "0")


@register.filter
def num(value) -> str:
    """12500 -> "12,500"."""
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return ""
