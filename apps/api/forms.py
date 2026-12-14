from django import forms
from django.utils.translation import gettext_lazy as _

from . import outbound
from .catalog import EVENTS, SCOPE_FEATURES, SCOPES

EVENT_FEATURES = {"deal": "sales", "ticket": "helpdesk"}  # event prefix -> plan feature

EXPIRY_CHOICES = [
    ("", _("Never")),
    ("30", _("In 30 days")),
    ("90", _("In 90 days")),
    ("365", _("In a year")),
]


def scope_choices(company) -> list[tuple[str, str]]:
    return [
        (code, label)
        for code, (_group, label) in SCOPES.items()
        if not SCOPE_FEATURES.get(code) or company.has_feature(SCOPE_FEATURES[code])
    ]


def event_choices(company) -> list[tuple[str, str]]:
    choices = []
    for code, (_group, label) in EVENTS.items():
        feature = EVENT_FEATURES.get(code.split(".", 1)[0])
        if feature is None or company.has_feature(feature):
            choices.append((code, label))
    return choices


class ApiKeyForm(forms.Form):
    name = forms.CharField(
        label=_("Name"),
        max_length=100,
        help_text=_("Where the key is used, e.g. “Online shop” or “Accounting sync”."),
    )
    scopes = forms.MultipleChoiceField(
        label=_("What it may do"),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Tick at least one thing the key may do.")},
    )
    expires = forms.ChoiceField(label=_("Expires"), choices=EXPIRY_CHOICES, required=False)

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["scopes"].choices = scope_choices(company)


class WebhookForm(forms.Form):
    url = forms.URLField(
        label=_("Address"),
        max_length=500,
        assume_scheme="https",
        help_text=_("Your system's https:// address. We POST JSON there, signed with the secret."),
    )
    description = forms.CharField(label=_("Description"), max_length=200, required=False)
    events = forms.MultipleChoiceField(
        label=_("Events"),
        widget=forms.CheckboxSelectMultiple,
        error_messages={"required": _("Tick at least one event.")},
    )

    def __init__(self, *args, company, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["events"].choices = event_choices(company)

    def clean_url(self):
        try:
            return outbound.check_url(self.cleaned_data["url"])
        except outbound.AddressRefused as exc:
            raise forms.ValidationError(str(exc)) from exc
