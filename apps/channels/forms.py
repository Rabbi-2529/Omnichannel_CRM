# ruff: noqa: E501 - the field table below reads better one field per line
"""Forms to connect and edit channels. One form class; its fields depend on the channel type.

Secrets (API keys, tokens, passwords) are never shown again: leaving the box empty keeps the saved one.
"""

from decimal import Decimal

from django import forms
from django.utils.translation import gettext_lazy as _

from apps.core import platform
from apps.rbac.models import Team

from . import meta_login
from .models import ChannelAccount, MetaApp, WebWidget

SECURITY_CHOICES = [("ssl", "SSL/TLS"), ("starttls", "STARTTLS"), ("none", _("None (not safe)"))]

# (name, kind, field factory, where) ; where: credentials / settings / external
SPEC = {
    "webchat": [],
    "sms": [
        ("api_url", lambda: forms.URLField(label=_("SMS API address"), assume_scheme="https",
            help_text=_("The sms_server API, for example https://sms.example.com/api/v1")), "credentials"),
        ("api_key", lambda: forms.CharField(label=_("API key"), widget=forms.PasswordInput(render_value=False),
            help_text=_("From your SMS account: Developer / API settings."), required=False), "secret"),
        ("sender_id", lambda: forms.CharField(label=_("Sender ID"), max_length=30,
            help_text=_("Masking name or non-masking number allowed on your SMS account.")), "credentials"),
        ("masking", lambda: forms.BooleanField(label=_("This is a masking sender ID (a name)"), required=False), "settings"),
        ("rate", lambda: forms.DecimalField(label=_("Price per SMS part (for the cost shown before sending)"),
            required=False, min_value=Decimal("0"), max_digits=6, decimal_places=4,
            help_text=_("Your rate in taka; empty = no cost shown.")), "settings"),
    ],
    "email": [
        ("from_email", lambda: forms.EmailField(label=_("Email address"),
            help_text=_("The mailbox customers write to, for example support@yourcompany.com.")), "external"),
        ("from_name", lambda: forms.CharField(label=_("Name on sent emails"), max_length=100, required=False), "settings"),
        ("imap_host", lambda: forms.CharField(label=_("IMAP server"), max_length=200), "credentials"),
        ("imap_port", lambda: forms.IntegerField(label=_("IMAP port"), initial=993, min_value=1, max_value=65535), "credentials"),
        ("imap_security", lambda: forms.ChoiceField(label=_("IMAP security"), choices=SECURITY_CHOICES, initial="ssl"), "credentials"),
        ("imap_username", lambda: forms.CharField(label=_("IMAP user name"), max_length=200), "credentials"),
        ("imap_password", lambda: forms.CharField(label=_("IMAP password"), required=False,
            widget=forms.PasswordInput(render_value=False), help_text=_("For Gmail and Outlook use an app password.")), "secret"),
        ("folder", lambda: forms.CharField(label=_("Folder"), initial="INBOX", max_length=100, required=False), "settings"),
        ("smtp_host", lambda: forms.CharField(label=_("SMTP server"), max_length=200), "credentials"),
        ("smtp_port", lambda: forms.IntegerField(label=_("SMTP port"), initial=587, min_value=1, max_value=65535), "credentials"),
        ("smtp_security", lambda: forms.ChoiceField(label=_("SMTP security"), choices=SECURITY_CHOICES, initial="starttls"), "credentials"),
        ("smtp_username", lambda: forms.CharField(label=_("SMTP user name"), max_length=200), "credentials"),
        ("smtp_password", lambda: forms.CharField(label=_("SMTP password"), required=False,
            widget=forms.PasswordInput(render_value=False)), "secret"),
        ("signature", lambda: forms.CharField(label=_("Signature"), required=False, widget=forms.Textarea(attrs={"rows": 3}),
            help_text=_("Added under every reply. {agent} = the name of the person answering.")), "settings"),
    ],
    "whatsapp": [
        ("phone_number_id", lambda: forms.CharField(label=_("Phone number ID"), max_length=50,
            help_text=_("Meta Business: WhatsApp Manager, API setup.")), "external"),
        ("waba_id", lambda: forms.CharField(label=_("WhatsApp Business account ID"), max_length=50), "credentials"),
        ("access_token", lambda: forms.CharField(label=_("Access token"), required=False,
            widget=forms.PasswordInput(render_value=False),
            help_text=_("A permanent system-user token with whatsapp_business_messaging and whatsapp_business_management.")), "secret"),
    ],
    "messenger": [
        ("page_id", lambda: forms.CharField(label=_("Facebook page ID"), max_length=50), "external"),
        ("access_token", lambda: forms.CharField(label=_("Page access token"), required=False,
            widget=forms.PasswordInput(render_value=False)), "secret"),
        ("human_agent", lambda: forms.BooleanField(label=_("Use the “human agent” tag (reply up to 7 days)"),
            required=False, help_text=_("Only when Meta approved this permission for the app.")), "settings"),
    ],
    "instagram": [
        ("account_id", lambda: forms.CharField(label=_("Instagram professional account ID"), max_length=50), "external"),
        ("access_token", lambda: forms.CharField(label=_("Page access token"), required=False,
            widget=forms.PasswordInput(render_value=False),
            help_text=_("Token of the Facebook page linked to this Instagram account.")), "secret"),
        ("human_agent", lambda: forms.BooleanField(label=_("Use the “human agent” tag (reply up to 7 days)"),
            required=False), "settings"),
    ],
    "telegram": [
        ("bot_token", lambda: forms.CharField(label=_("Bot token"), required=False,
            widget=forms.PasswordInput(render_value=False),
            help_text=_("Create a bot with @BotFather in Telegram and paste the token it gives you.")), "secret"),
    ],
}  # fmt: skip


class ChannelForm(forms.Form):
    name = forms.CharField(label=_("Name"), max_length=100, help_text=_("Only your team sees it."))
    default_team = forms.ModelChoiceField(
        label=_("Team for new conversations"),
        queryset=Team.objects.none(),
        required=False,
        empty_label=_("No team"),
    )

    def __init__(
        self, *args, company, channel_type: str, instance: ChannelAccount | None = None, pages=(), **kwargs
    ):
        """pages: from "Continue with Facebook" (meta_login.saved_pages); they replace the page ID and
        token boxes with a list to choose from."""
        self.company = company
        self.channel_type = channel_type
        self.instance = instance
        super().__init__(*args, **kwargs)
        self.fields["default_team"].queryset = Team.objects.for_company(company)
        for name, factory, _where in SPEC[channel_type]:
            self.fields[name] = factory()
        if instance is not None:
            self.initial.update({"name": instance.name, "default_team": instance.default_team})
            for name, _factory, where in SPEC[channel_type]:
                if where == "credentials":
                    self.initial[name] = instance.credential(name)
                elif where == "settings":
                    self.initial[name] = instance.setting(name)
                elif where == "external":
                    self.initial[name] = instance.external_id
                elif where == "secret" and instance.credential(name):
                    self.fields[name].help_text = _("Saved. Leave empty to keep it.")
        else:
            for name, _factory, where in SPEC[channel_type]:
                if where == "secret":
                    self.fields[name].required = True
            if channel_type == "sms":
                self.initial.setdefault("api_url", platform.value("sms_api_url"))
                self.initial.setdefault("sender_id", platform.value("sms_sender_id"))
        self.page_tokens = {page["id"]: page["token"] for page in pages}
        if pages:
            self.fields["page_id"] = forms.ChoiceField(
                label=_("Facebook page"),
                choices=[(page["id"], f"{page['name']} ({page['id']})") for page in pages],
                help_text=_("Facebook gave the access token of this page. It is saved when you connect."),
            )
            del self.fields["access_token"]

    def secret_fields(self):
        return [name for name, _f, where in SPEC[self.channel_type] if where == "secret"]

    def values(self) -> dict:
        """credentials, settings and external_id built from the cleaned data (secrets kept when empty)."""
        data = self.cleaned_data
        credentials = dict((self.instance.credentials or {}) if self.instance else {})
        settings = dict((self.instance.settings or {}) if self.instance else {})
        external_id = self.instance.external_id if self.instance else ""
        for name, _factory, where in SPEC[self.channel_type]:
            value = data.get(name)
            if isinstance(value, Decimal):
                value = str(value)
            if where == "credentials":
                credentials[name] = value if value is not None else ""
            elif where == "secret":
                if value:
                    credentials[name] = value.strip()
            elif where == "settings":
                settings[name] = value
            elif where == "external":
                external_id = str(value or "").strip()
        if external_id in self.page_tokens:
            credentials["access_token"] = self.page_tokens[external_id]
        if self.channel_type == "email":
            credentials["from_email"] = external_id.lower()
            external_id = external_id.lower()
        return {"credentials": credentials, "settings": settings, "external_id": external_id}


class MetaAppForm(forms.Form):
    """The company's own Meta app. The secret is checked with Facebook before it is saved."""

    app_id = forms.CharField(label=_("App ID"), max_length=50)
    app_secret = forms.CharField(
        label=_("App secret"),
        max_length=200,
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
    )

    def __init__(self, *args, saved: MetaApp | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = saved
        self.fields["app_secret"].required = saved is None
        if saved:
            self.initial["app_id"] = saved.app_id
            self.fields["app_secret"].help_text = _("Saved. Leave empty to keep it.")

    def clean_app_id(self):
        value = self.cleaned_data["app_id"].strip()
        if not (value.isascii() and value.isdigit()):
            raise forms.ValidationError(_("The App ID has only digits."))
        return value

    def clean(self):
        data = super().clean()
        app_id = data.get("app_id")
        secret = data.get("app_secret") or (self.saved.app_secret if self.saved else "")
        data["app_secret"] = secret
        if app_id and secret and self.has_changed() and not meta_login.app_accepted(app_id, secret):
            self.add_error(
                "app_secret",
                _("Facebook does not accept this App ID and App secret together. Copy both again."),
            )
        return data


class WidgetForm(forms.ModelForm):
    allowed_domains_text = forms.CharField(
        label=_("Websites that may show the chat"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3, "placeholder": "example.com\nshop.example.com"}),
        help_text=_("One per line, without https://. Subdomains are included. Empty = any website."),
    )
    prechat_name = forms.ChoiceField(label=_("Name"), choices=[], required=False)
    prechat_email = forms.ChoiceField(label=_("Email"), choices=[], required=False)
    prechat_mobile = forms.ChoiceField(label=_("Mobile"), choices=[], required=False)

    class Meta:
        model = WebWidget
        fields = [
            "title",
            "greeting",
            "launcher_text",
            "color",
            "position",
            "prechat_enabled",
            "offline_message",
            "show_agent_names",
            "language",
        ]
        labels = {
            "title": _("Title"),
            "greeting": _("Greeting"),
            "launcher_text": _("Text next to the bubble"),
            "color": _("Color"),
            "position": _("Corner"),
            "prechat_enabled": _("Ask for details before the chat starts"),
            "offline_message": _("When nobody is online"),
            "show_agent_names": _("Show who is answering"),
            "language": _("Language"),
        }
        widgets = {
            "color": forms.TextInput(attrs={"type": "color", "class": "form-control form-control-color"}),
            "greeting": forms.Textarea(attrs={"rows": 2}),
            "offline_message": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        rules = [("off", _("Do not ask")), ("optional", _("Ask, not required")), ("required", _("Required"))]
        current = self.instance.prechat()
        for key in WebWidget.PRECHAT_FIELDS:
            field = self.fields[f"prechat_{key}"]
            field.choices = rules
            field.initial = current[key]
        self.fields["allowed_domains_text"].initial = "\n".join(self.instance.allowed_domains or [])
        self.fields["language"] = forms.ChoiceField(
            label=_("Language"),
            required=False,
            choices=[("", _("The visitor's browser language")), ("en", "English"), ("bn", "বাংলা")],
        )

    def clean_color(self):
        import re

        value = self.cleaned_data["color"]
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", value or ""):
            raise forms.ValidationError(_("Choose a color."))
        return value.lower()

    def clean_allowed_domains_text(self):
        import re
        from urllib.parse import urlsplit

        domains = []
        for line in self.cleaned_data["allowed_domains_text"].splitlines():
            line = line.strip().lower()
            if not line:
                continue
            host = urlsplit(line if "://" in line else f"https://{line}").hostname or ""
            host = host.removeprefix("www.")
            if not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}|localhost", host):
                raise forms.ValidationError(_("%(line)s is not a website address.") % {"line": line})
            if host not in domains:
                domains.append(host)
        return domains[:50]

    def save(self, commit=True):
        widget = super().save(commit=False)
        widget.allowed_domains = self.cleaned_data["allowed_domains_text"]
        widget.prechat_fields = {
            key: self.cleaned_data[f"prechat_{key}"] or "off" for key in WebWidget.PRECHAT_FIELDS
        }
        if commit:
            widget.save()
        return widget
