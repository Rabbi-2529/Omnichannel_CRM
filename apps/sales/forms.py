from decimal import Decimal

from django import forms
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.core.forms import TenantModelForm
from apps.crm.forms import AjaxModelSelect
from apps.crm.models import Account, Contact

from .models import Deal, DealItem, Pipeline, Product, Stage

CURRENCIES = [("BDT", "BDT ৳"), ("USD", "USD $"), ("EUR", "EUR €"), ("GBP", "GBP £"), ("INR", "INR ₹")]
DATE_WIDGET = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")


class StageChoiceField(forms.ModelChoiceField):
    """Stages grouped by pipeline (one dropdown picks both)."""

    def label_from_instance(self, obj):
        return obj.name


class DealForm(TenantModelForm):
    contact = forms.ModelChoiceField(
        label=_("Contact"),
        queryset=Contact.objects.none(),
        required=False,
        to_field_name="public_id",
        empty_label=_("No contact"),
        widget=AjaxModelSelect(reverse_lazy("app:contact_lookup")),
    )
    account = forms.ModelChoiceField(
        label=_("Account"),
        queryset=Account.objects.none(),
        required=False,
        to_field_name="public_id",
        empty_label=_("No account"),
        widget=AjaxModelSelect(reverse_lazy("app:account_lookup")),
    )
    stage = StageChoiceField(label=_("Stage"), queryset=Stage.objects.none(), empty_label=None)
    currency = forms.ChoiceField(label=_("Currency"), choices=CURRENCIES, initial="BDT")

    class Meta:
        model = Deal
        fields = [
            "title",
            "contact",
            "account",
            "stage",
            "value",
            "currency",
            "expected_close",
            "owner",
            "description",
        ]
        labels = {
            "title": _("Deal"),
            "value": _("Value"),
            "expected_close": _("Expected to close"),
            "owner": _("Owner"),
            "description": _("Details"),
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "expected_close": DATE_WIDGET,
            "value": forms.NumberInput(attrs={"min": "0", "step": "0.01"}),
        }

    def __init__(self, *args, user, pipelines, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contact"].queryset = Contact.objects.for_company(self.company).alive()
        self.fields["contact"].label_from_instance = lambda c: (
            f"{c.full_name} · {c.mobile or c.email}".rstrip(" ·")
        )
        self.fields["account"].queryset = Account.objects.for_company(self.company)
        stages = (
            Stage.objects.for_company(self.company)
            .select_related("pipeline")
            .order_by("pipeline__sort_order", "pipeline__name", "sort_order", "id")
        )
        self.fields["stage"].queryset = stages
        groups = []
        for pipeline in pipelines:
            groups.append((pipeline.name, [(s.pk, s.name) for s in stages if s.pipeline_id == pipeline.pk]))
        self.fields["stage"].choices = groups if len(groups) > 1 else groups[0][1]
        people = User.objects.filter(company=self.company, status=User.Status.ACTIVE).order_by("full_name")
        self.fields["owner"].queryset = people
        self.fields["owner"].empty_label = _("Nobody")
        if not user.can("deals.view_all"):
            # without "see all deals" people only own their deals (else a deal would vanish for them)
            self.fields["owner"].disabled = True
            self.fields["owner"].help_text = _("You own the deals you add.")
            if not self.instance.pk:
                self.initial["owner"] = user
        if self.instance.pk:
            for name in ("contact", "account"):
                value = getattr(self.instance, name)
                if value is not None:
                    self.initial[name] = value
            if self.instance.items.exists():
                self.fields["value"].disabled = True
                self.fields["value"].help_text = _("The total of the products below.")

    def clean_value(self):
        value = self.cleaned_data.get("value")
        if value is not None and value < 0:
            raise forms.ValidationError(_("The value cannot be below zero."))
        return value if value is not None else Decimal("0")

    def deal_data(self) -> dict:
        data = {
            k: self.cleaned_data.get(k)
            for k in (
                "title",
                "contact",
                "account",
                "value",
                "currency",
                "expected_close",
                "owner",
                "description",
            )
        }
        stage = self.cleaned_data["stage"]
        data["stage"] = stage
        data["pipeline"] = stage.pipeline
        return data


class LostForm(forms.Form):
    lost_reason = forms.CharField(label=_("Why was it lost?"), max_length=255, required=False)


class DealItemForm(TenantModelForm):
    class Meta:
        model = DealItem
        fields = ["product", "name", "quantity", "unit_price"]
        labels = {
            "product": _("Product"),
            "name": _("Name"),
            "quantity": _("How many"),
            "unit_price": _("Price each"),
        }
        widgets = {
            "quantity": forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
            "unit_price": forms.NumberInput(attrs={"min": "0", "step": "0.01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.for_company(self.company).filter(is_active=True)
        self.fields["product"].required = False
        self.fields["product"].empty_label = _("Not from the list")
        self.fields["name"].required = False
        self.fields["unit_price"].required = False

    def clean(self):
        cleaned = super().clean()
        product = cleaned.get("product")
        if not product and not (cleaned.get("name") or "").strip():
            self.add_error("name", _("Pick a product or type a name."))
        quantity = cleaned.get("quantity")
        if quantity is not None and quantity <= 0:
            self.add_error("quantity", _("At least a little: more than 0."))
        price = cleaned.get("unit_price")
        if price is not None and price < 0:
            self.add_error("unit_price", _("The price cannot be below zero."))
        return cleaned


# --- Settings -------------------------------------------------------------------------------------
class PipelineForm(TenantModelForm):
    class Meta:
        model = Pipeline
        fields = ["name", "is_default"]
        labels = {"name": _("Name"), "is_default": _("Default pipeline for new deals")}

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        others = (
            Pipeline.objects.for_company(self.company).filter(name__iexact=name).exclude(pk=self.instance.pk)
        )
        if others.exists():
            raise forms.ValidationError(_("There is already a pipeline with this name."))
        return name


class StageForm(TenantModelForm):
    class Meta:
        model = Stage
        fields = ["name", "probability"]
        labels = {"name": _("Stage"), "probability": _("Chance of winning (%)")}
        widgets = {"probability": forms.NumberInput(attrs={"min": "0", "max": "100"})}

    def clean_probability(self):
        value = self.cleaned_data.get("probability") or 0
        if value > 100:
            raise forms.ValidationError(_("At most 100."))
        return value


class ProductForm(TenantModelForm):
    class Meta:
        model = Product
        fields = ["name", "sku", "price", "description", "is_active"]
        labels = {
            "name": _("Name"),
            "sku": _("Code (SKU)"),
            "price": _("Price"),
            "description": _("Short description"),
            "is_active": _("Can be added to deals"),
        }
        widgets = {"price": forms.NumberInput(attrs={"min": "0", "step": "0.01"})}

    def clean_price(self):
        price = self.cleaned_data.get("price") or Decimal("0")
        if price < 0:
            raise forms.ValidationError(_("The price cannot be below zero."))
        return price
