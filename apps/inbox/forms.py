from django import forms
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.companies.models import CompanySettings
from apps.core.forms import TenantModelForm

from .models import CannedResponse


class InboxSettingsForm(forms.ModelForm):
    class Meta:
        model = CompanySettings
        fields = [
            "auto_assign_mode",
            "auto_assign_online_only",
            "auto_assign_sticky",
            "reopen_hours",
            "unassigned_alert_minutes",
            "idle_resolve_hours",
            "welcome_message",
            "away_message",
        ]
        labels = {
            "auto_assign_mode": _("Give new conversations to"),
            "auto_assign_online_only": _("Only people who are online and available"),
            "auto_assign_sticky": _("The same person as last time, when they can take it"),
            "reopen_hours": _("Reopen a resolved conversation when the customer writes within (hours)"),
            "unassigned_alert_minutes": _("Warn managers when nobody took a conversation for (minutes)"),
            "idle_resolve_hours": _("Resolve conversations nobody wrote in for (hours)"),
            "welcome_message": _("Welcome message"),
            "away_message": _("Away message"),
        }
        help_texts = {
            "auto_assign_mode": _(
                "Manual: people take conversations themselves. Round-robin: in turn. Least busy: the person "
                "with the fewest open conversations. A team decides with its own “auto-assign” switch."
            ),
            "reopen_hours": _("Later messages start a new conversation."),
            "unassigned_alert_minutes": _("0 = never."),
            "idle_resolve_hours": _(
                "0 = never. Only conversations whose last message was ours; no rating request is sent."
            ),
            "welcome_message": _(
                "Sent to the first message of a new conversation inside business hours (the away message "
                "covers the rest). Not for email. Empty = none."
            ),
            "away_message": _(
                "Sent once (every 12 hours at most) when a customer writes outside business hours. "
                "Not for email. Empty = none."
            ),
        }
        widgets = {
            "away_message": forms.Textarea(attrs={"rows": 3}),
            "welcome_message": forms.Textarea(attrs={"rows": 3}),
        }

    def clean_idle_resolve_hours(self):
        value = self.cleaned_data["idle_resolve_hours"]
        if value > 24 * 90:
            raise forms.ValidationError(_("90 days at most."))
        return value

    def clean_reopen_hours(self):
        value = self.cleaned_data["reopen_hours"]
        if value > 24 * 30:
            raise forms.ValidationError(_("30 days at most."))
        return value


class CannedResponseForm(TenantModelForm):
    # A plain text box: "/Price List" is turned into "price-list" below instead of being refused.
    shortcut = forms.CharField(
        label=_("Shortcut"),
        max_length=60,
        help_text=_("Type / and this word in the reply box. Letters, numbers and dashes."),
    )

    class Meta:
        model = CannedResponse
        fields = ["shortcut", "title", "body", "is_shared", "team"]
        labels = {
            "shortcut": _("Shortcut"),
            "title": _("Title"),
            "body": _("Reply"),
            "is_shared": _("Everyone can use it"),
            "team": _("Only for this team"),
        }
        help_texts = {
            "body": _("{name} is the customer's name, {first_name} the first name, {agent} yours."),
            "is_shared": _("Off: only you see it."),
        }
        widgets = {"body": forms.Textarea(attrs={"rows": 5})}

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["team"].required = False
        self.fields["team"].empty_label = _("Every team")

    def clean_shortcut(self):
        value = slugify(self.cleaned_data["shortcut"].lstrip("/"), allow_unicode=True)[:40]
        if not value:
            raise forms.ValidationError(_("Use letters, numbers and dashes."))
        clash = (
            CannedResponse.objects.for_company(self.company)
            .filter(shortcut=value)
            .exclude(pk=self.instance.pk)
        )
        if clash.exists():
            raise forms.ValidationError(_("This shortcut is already used."))
        return value

    def save(self, commit=True):
        instance = super().save(commit=False)
        if instance.created_by_id is None:
            instance.created_by = self.user
        if commit:
            instance.save()
        return instance
