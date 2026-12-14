from django import forms
from django.urls import reverse_lazy
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.companies.models import CompanySettings
from apps.core.forms import TenantModelForm
from apps.crm.forms import AjaxModelSelect
from apps.crm.models import Contact
from apps.rbac.models import Team

from .models import PRIORITIES, SlaPolicy, Ticket, TicketCategory

PRIORITY_LABELS = dict(Ticket.Priority.choices)


def _contact_field():
    return forms.ModelChoiceField(
        label=_("Customer"),
        queryset=Contact.objects.none(),
        required=False,
        to_field_name="public_id",
        empty_label=_("No contact"),
        widget=AjaxModelSelect(reverse_lazy("app:contact_lookup")),
    )


class TicketForm(TenantModelForm):
    contact = _contact_field()

    class Meta:
        model = Ticket
        fields = ["subject", "description", "contact", "category", "priority", "assigned_to", "team"]
        labels = {
            "subject": _("Subject"),
            "description": _("What is the problem?"),
            "category": _("Category"),
            "priority": _("Priority"),
            "assigned_to": _("Who handles it"),
            "team": _("Team"),
        }
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contact"].queryset = Contact.objects.for_company(self.company).alive()
        self.fields["contact"].label_from_instance = lambda c: (
            f"{c.full_name} · {c.mobile or c.email}".rstrip(" ·")
        )
        self.fields["category"].queryset = TicketCategory.objects.for_company(self.company).filter(
            is_active=True
        )
        self.fields["category"].empty_label = _("No category")
        self.fields["assigned_to"].queryset = User.objects.filter(
            company=self.company, status=User.Status.ACTIVE
        ).order_by("full_name")
        self.fields["assigned_to"].empty_label = _("Nobody yet")
        self.fields["team"].queryset = Team.objects.filter(company=self.company).order_by("name")
        self.fields["team"].empty_label = _("No team")
        if self.instance.pk and self.instance.contact_id:
            self.initial["contact"] = self.instance.contact


class TicketDetailsForm(TenantModelForm):
    contact = _contact_field()

    class Meta:
        model = Ticket
        fields = ["subject", "description", "contact"]
        labels = {"subject": _("Subject"), "description": _("What is the problem?")}
        widgets = {"description": forms.Textarea(attrs={"rows": 5})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contact"].queryset = Contact.objects.for_company(self.company).alive()
        self.fields["contact"].label_from_instance = lambda c: (
            f"{c.full_name} · {c.mobile or c.email}".rstrip(" ·")
        )
        if self.instance.contact_id:
            self.initial["contact"] = self.instance.contact


# --- Settings -------------------------------------------------------------------------------------
class HelpdeskSettingsForm(forms.ModelForm):
    class Meta:
        model = CompanySettings
        fields = ["ticket_prefix", "csat_on_tickets", "csat_on_conversations", "csat_question"]
        labels = {
            "ticket_prefix": _("Ticket number prefix"),
            "csat_on_tickets": _("Ask the customer to rate us when a ticket is resolved"),
            "csat_on_conversations": _("Also when a conversation is resolved"),
            "csat_question": _("Question"),
        }
        help_texts = {
            "ticket_prefix": _("Tickets are numbered like TCK-000123."),
            "csat_question": _(
                "Empty = “How did we do? Please rate our help:”. A link to rate 1 to 5 follows."
            ),
        }

    def clean_ticket_prefix(self):
        value = (self.cleaned_data.get("ticket_prefix") or "").strip().upper()
        if not value.isalnum():
            raise forms.ValidationError(_("Use letters and digits only."))
        return value[:10]


class CategoryForm(TenantModelForm):
    class Meta:
        model = TicketCategory
        fields = ["name", "team", "sla_policy", "is_active"]
        labels = {
            "name": _("Name"),
            "team": _("Send its tickets to the team"),
            "sla_policy": _("SLA policy"),
            "is_active": _("Can be chosen for new tickets"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["team"].queryset = Team.objects.filter(company=self.company).order_by("name")
        self.fields["team"].empty_label = _("No team")
        self.fields["sla_policy"].empty_label = _("The default policy")

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        others = TicketCategory.objects.for_company(self.company).filter(name__iexact=name)
        if others.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(_("There is already a category with this name."))
        return name


class SlaPolicyForm(TenantModelForm):
    """Name, business hours switch and two targets per priority (in hours and minutes)."""

    class Meta:
        model = SlaPolicy
        fields = ["name", "business_hours_only", "is_default"]
        labels = {
            "name": _("Name"),
            "business_hours_only": _("Count business hours only"),
            "is_default": _("Default policy (tickets without a category policy)"),
        }
        help_texts = {"business_hours_only": _("Nights, closed days and holidays do not count.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        targets = self.instance.targets or {}
        for priority in PRIORITIES:
            for which, label in (("first", _("First answer")), ("resolve", _("Solved"))):
                minutes = int((targets.get(priority) or {}).get(which) or 0)
                self.fields[f"{priority}_{which}"] = forms.IntegerField(
                    label=f"{PRIORITY_LABELS[priority]}: {label}",
                    min_value=0,
                    max_value=60 * 24 * 90,
                    required=False,
                    initial=minutes,
                    widget=forms.NumberInput(attrs={"min": "0", "step": "5"}),
                )

    def target_rows(self):
        return [
            {
                "priority": priority,
                "label": PRIORITY_LABELS[priority],
                "first": self[f"{priority}_first"],
                "resolve": self[f"{priority}_resolve"],
            }
            for priority in PRIORITIES
        ]

    def save(self, commit=True):
        policy = super().save(commit=False)
        policy.targets = {
            priority: {
                "first": self.cleaned_data.get(f"{priority}_first") or 0,
                "resolve": self.cleaned_data.get(f"{priority}_resolve") or 0,
            }
            for priority in PRIORITIES
        }
        if commit:
            policy.save()
        return policy


class CsatAnswerForm(forms.Form):
    rating = forms.TypedChoiceField(
        choices=[(n, str(n)) for n in range(1, 6)], coerce=int, widget=forms.RadioSelect
    )
    comment = forms.CharField(required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 3}))
