from decimal import Decimal

from django import forms
from django.db.models import Q
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext_lazy

from apps.companies.models import Plan

from .services import MONTH_CHOICES


def plan_queryset(company=None):
    """Active plans, plus the company's own plan even when root has retired it."""
    condition = Q(is_active=True)
    if company is not None:
        condition |= Q(pk=company.plan_id)
    return Plan.objects.filter(condition).order_by("sort_order", "price_monthly", "name")


def month_label(months: int) -> str:
    return ngettext_lazy("%(n)s month", "%(n)s months", months) % {"n": months}


class PlanChoiceForm(forms.Form):
    """Company: which plan, for how long."""

    plan = forms.ModelChoiceField(queryset=Plan.objects.none(), to_field_name="code", label=_("Plan"))
    months = forms.TypedChoiceField(
        choices=[(m, month_label(m)) for m in MONTH_CHOICES], coerce=int, initial=1, label=_("Pay for")
    )

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = plan_queryset(company)


class ManualPaymentForm(forms.Form):
    """Root: money that came another way."""

    METHODS = [
        ("Bank transfer", _("Bank transfer")),
        ("Cash", _("Cash")),
        ("Cheque", _("Cheque")),
        ("bKash / Nagad (send money)", _("bKash / Nagad (send money)")),
        ("Other", _("Other")),
    ]
    amount = forms.DecimalField(
        label=_("Amount received (৳)"), max_digits=12, decimal_places=2, min_value=Decimal("0")
    )
    method = forms.ChoiceField(choices=METHODS, label=_("How it was paid"))
    reference = forms.CharField(
        label=_("Reference"),
        max_length=100,
        required=False,
        help_text=_("Bank reference, receipt or cheque number"),
    )
    note = forms.CharField(label=_("Note"), max_length=255, required=False)


class RootInvoiceForm(forms.Form):
    """Root: an invoice for a company (a different price is allowed, with a note why)."""

    plan = forms.ModelChoiceField(queryset=Plan.objects.none(), to_field_name="code", label=_("Plan"))
    months = forms.IntegerField(label=_("Months"), min_value=1, max_value=24, initial=1)
    price = forms.DecimalField(
        label=_("Price (৳)"),
        required=False,
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0"),
        help_text=_("Empty = the plan's price for these months"),
    )
    note = forms.CharField(label=_("Note on the invoice"), max_length=255, required=False)

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = plan_queryset(company)

    def clean(self):
        data = super().clean()
        if data.get("price") is not None and not (data.get("note") or "").strip():
            self.add_error("note", _("Say why the price is different (it is printed on the invoice)."))
        return data
