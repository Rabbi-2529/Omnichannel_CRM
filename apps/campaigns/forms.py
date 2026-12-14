from django import forms
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.channels.models import ChannelAccount, MessageTemplate
from apps.core.forms import TenantModelForm
from apps.crm.models import Segment, Tag

from .models import Campaign
from .services import campaign_channels


class ChannelChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} · {obj.get_type_display()}"


class TemplateChoice(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} ({obj.language}) · {obj.channel_account.name}"


class CampaignForm(TenantModelForm):
    channel_account = ChannelChoice(
        label=_("Send through"), queryset=ChannelAccount.objects.none(), empty_label=None
    )
    template = TemplateChoice(
        label=_("WhatsApp template"),
        queryset=MessageTemplate.objects.none(),
        required=False,
        empty_label=_("Choose a template"),
    )
    template_values = forms.CharField(
        label=_("Template values"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "One per line, for {{1}}, {{2}}, ... of the template. {name} and {first_name} work here too."
        ),
    )

    class Meta:
        model = Campaign
        fields = [
            "name",
            "channel_account",
            "audience",
            "segment",
            "tag",
            "subject",
            "body",
            "template",
            "add_optout_link",
            "rate_per_minute",
        ]
        labels = {
            "name": _("Campaign name"),
            "audience": _("Who gets it"),
            "segment": _("Saved view"),
            "tag": _("Tag"),
            "subject": _("Email subject"),
            "body": _("Message"),
            "add_optout_link": _("Add an unsubscribe link to each SMS"),
            "rate_per_minute": _("Speed (messages per minute)"),
        }
        help_texts = {
            "name": _("Only you and your team see it."),
            "body": _("{name}, {first_name} and {company} are filled in for each contact."),
            "add_optout_link": _("Needed by law in many places. Each SMS gets a short personal link."),
            "rate_per_minute": _("Slower is kinder to your SMS / email account. 10 to 1000."),
        }
        widgets = {
            "body": forms.Textarea(attrs={"rows": 6}),
            "audience": forms.RadioSelect,
            "rate_per_minute": forms.NumberInput(attrs={"min": "10", "max": "1000", "step": "10"}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["channel_account"].queryset = campaign_channels(self.company)
        self.fields["segment"].queryset = Segment.objects.for_company(self.company).filter(
            Q(is_shared=True) | Q(created_by=user)
        )
        self.fields["segment"].empty_label = _("Choose a saved view")
        self.fields["tag"].queryset = Tag.objects.for_company(self.company)
        self.fields["tag"].empty_label = _("Choose a tag")
        self.fields["template"].queryset = MessageTemplate.objects.filter(
            channel_account__company=self.company, status=MessageTemplate.Status.APPROVED
        ).select_related("channel_account")
        if self.instance.pk:
            self.initial["template_values"] = "\n".join(
                str(v) for v in self.instance.template_variables or []
            )

    def clean_rate_per_minute(self):
        value = self.cleaned_data.get("rate_per_minute") or 0
        if not 10 <= value <= 1000:
            raise forms.ValidationError(_("Between 10 and 1000."))
        return value

    def clean(self):
        cleaned = super().clean()
        channel = cleaned.get("channel_account")
        audience = cleaned.get("audience")
        if audience == Campaign.Audience.SEGMENT and not cleaned.get("segment"):
            self.add_error("segment", _("Choose a saved view of contacts."))
        if audience == Campaign.Audience.TAG and not cleaned.get("tag"):
            self.add_error("tag", _("Choose a tag."))
        if channel is None:
            return cleaned
        if channel.type == "whatsapp":
            template = cleaned.get("template")
            if template is None:
                self.add_error("template", _("Outside a chat WhatsApp only allows approved templates."))
            elif template.channel_account_id != channel.pk:
                self.add_error("template", _("This template belongs to another WhatsApp number."))
        else:
            cleaned["template"] = None
            if not (cleaned.get("body") or "").strip():
                self.add_error("body", _("Write the message."))
        if channel.type == "email" and not (cleaned.get("subject") or "").strip():
            self.add_error("subject", _("Emails need a subject."))
        return cleaned

    def save(self, commit=True):
        campaign = super().save(commit=False)
        values = [
            v.strip() for v in (self.cleaned_data.get("template_values") or "").splitlines() if v.strip()
        ]
        campaign.template_variables = values
        if campaign.channel_account.type != "email":
            campaign.subject = ""
        if campaign.audience != Campaign.Audience.SEGMENT:
            campaign.segment = None
        if campaign.audience != Campaign.Audience.TAG:
            campaign.tag = None
        if commit:
            campaign.save()
        return campaign


class LaunchForm(forms.Form):
    when = forms.ChoiceField(choices=[("now", _("Now")), ("later", _("Later"))], initial="now")
    scheduled_at = forms.DateTimeField(
        label=_("Send at"),
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("when") == "later":
            at = cleaned.get("scheduled_at")
            if at is None:
                self.add_error("scheduled_at", _("Choose when."))
            elif at <= timezone.now():
                self.add_error("scheduled_at", _("This time has already passed."))
        return cleaned


class TestSendForm(forms.Form):
    address = forms.CharField(label=_("Send a test to"), max_length=255)
