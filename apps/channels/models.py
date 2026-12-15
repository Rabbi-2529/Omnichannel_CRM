"""Channels (phases 5 and 6): the company's connected accounts (website chat, SMS, email, WhatsApp,
Messenger, Instagram, Telegram), the raw webhook log, WhatsApp message templates, the website
chat widget and its visitors.

Credentials (API keys, tokens, passwords) are stored encrypted and never shown again in full.
"""

import hashlib
import secrets

from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.crypto import EncryptedJSONField, EncryptedTextField
from apps.core.models import TenantModel


def new_secret() -> str:
    return secrets.token_urlsafe(24)


def new_widget_key() -> str:
    return secrets.token_urlsafe(16)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ChannelAccount(TenantModel):
    class Type(models.TextChoices):
        WEBCHAT = "webchat", _("Website chat")
        SMS = "sms", _("SMS")
        EMAIL = "email", _("Email")
        WHATSAPP = "whatsapp", _("WhatsApp")
        MESSENGER = "messenger", _("Messenger")
        INSTAGRAM = "instagram", _("Instagram")
        TELEGRAM = "telegram", _("Telegram")

    class Status(models.TextChoices):
        CONNECTED = "connected", _("Connected")
        ERROR = "error", _("Needs attention")
        DISABLED = "disabled", _("Turned off")

    type = models.CharField(max_length=20, choices=Type.choices)
    name = models.CharField(max_length=100)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.CONNECTED)
    # The provider's id for this account: WhatsApp phone number id, Facebook page id, Instagram
    # account id, Telegram bot id, mailbox address. Webhooks find the channel by it.
    external_id = models.CharField(max_length=255, blank=True, db_index=True)
    credentials = EncryptedJSONField(null=True, blank=True)
    settings = models.JSONField(default=dict, blank=True)
    # Secret for this channel's own webhook URL (Telegram secret token, ...).
    webhook_secret = models.CharField(max_length=64, default=new_secret, editable=False)
    default_team = models.ForeignKey(
        "rbac.Team", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    last_error = models.CharField(max_length=500, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["type", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["type", "external_id"],
                condition=~Q(external_id="") & ~Q(status="disabled"),
                name="uniq_live_channel_external_id",
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_type_display()}: {self.name}"

    @property
    def is_live(self) -> bool:
        return self.status != self.Status.DISABLED

    def credential(self, key: str, default: str = "") -> str:
        return (self.credentials or {}).get(key, default)

    def setting(self, key: str, default=None):
        return (self.settings or {}).get(key, default)

    @property
    def icon(self) -> str:
        return CHANNEL_ICONS.get(self.type, "ti-message")

    @property
    def color(self) -> str:
        return CHANNEL_COLORS.get(self.type, "secondary")


CHANNEL_ICONS = {
    "webchat": "ti-message-chatbot",
    "sms": "ti-message-2",
    "email": "ti-mail",
    "whatsapp": "ti-brand-whatsapp",
    "messenger": "ti-brand-messenger",
    "instagram": "ti-brand-instagram",
    "telegram": "ti-brand-telegram",
}
CHANNEL_COLORS = {
    "webchat": "blue",
    "sms": "orange",
    "email": "purple",
    "whatsapp": "green",
    "messenger": "azure",
    "instagram": "pink",
    "telegram": "cyan",
}


class MetaApp(TenantModel):
    """The company's own app at developers.facebook.com (see meta_app.py)."""

    app_id = models.CharField(max_length=50)
    app_secret = EncryptedTextField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["company"], name="uniq_meta_app_company")]

    def __str__(self) -> str:
        return self.app_id


class WebhookEvent(models.Model):
    """Every webhook call as it arrived (kept 30 days). Saved first, answered at once, worked on by
    the "inbound" queue, so a slow step never makes the provider retry or give up."""

    class Status(models.TextChoices):
        RECEIVED = "received", _("Received")
        PROCESSED = "processed", _("Done")
        IGNORED = "ignored", _("Ignored")
        FAILED = "failed", _("Failed")

    provider = models.CharField(max_length=20)
    channel_account = models.ForeignKey(
        ChannelAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name="webhook_events"
    )
    # Set when the call came to a company's own callback URL: it may reach only this company's channels.
    company = models.ForeignKey(
        "companies.Company", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    event_id = models.CharField(max_length=255, blank=True)
    headers = models.JSONField(default=dict, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RECEIVED)
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-received_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "event_id"], condition=~Q(event_id=""), name="uniq_webhook_event"
            )
        ]

    def __str__(self) -> str:
        return f"{self.provider} {self.event_id or self.pk}"


class MessageTemplate(TenantModel):
    """A WhatsApp message template approved by Meta (synced from the WhatsApp Business account).
    Outside the 24-hour window only these can be sent."""

    class Status(models.TextChoices):
        APPROVED = "approved", _("Approved")
        PENDING = "pending", _("Waiting for Meta")
        REJECTED = "rejected", _("Rejected")
        PAUSED = "paused", _("Paused")
        DISABLED = "disabled", _("Turned off")

    channel_account = models.ForeignKey(ChannelAccount, on_delete=models.CASCADE, related_name="templates")
    name = models.CharField(max_length=512)
    language = models.CharField(max_length=20)
    category = models.CharField(max_length=30, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    body = models.TextField(blank=True)
    components = models.JSONField(default=list, blank=True)
    external_id = models.CharField(max_length=100, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name", "language"]
        constraints = [
            models.UniqueConstraint(
                fields=["channel_account", "name", "language"], name="uniq_message_template"
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.language})"

    @property
    def variable_count(self) -> int:
        """How many {{1}}, {{2}} ... the body needs."""
        import re

        numbers = {int(n) for n in re.findall(r"\{\{\s*(\d+)\s*\}\}", self.body or "")}
        return max(numbers) if numbers else 0

    def header(self) -> dict | None:
        for component in self.components or []:
            if str(component.get("type", "")).upper() == "HEADER":
                return component
        return None

    def render(self, values: list[str]) -> str:
        import re

        def fill(match):
            index = int(match.group(1)) - 1
            return values[index] if 0 <= index < len(values) else match.group(0)

        return re.sub(r"\{\{\s*(\d+)\s*\}\}", fill, self.body or "")


class WebWidget(TenantModel):
    """The website chat bubble of one website-chat channel."""

    channel_account = models.OneToOneField(ChannelAccount, on_delete=models.CASCADE, related_name="widget")
    key = models.CharField(max_length=64, unique=True, default=new_widget_key, editable=False)
    allowed_domains = models.JSONField(default=list, blank=True)
    color = models.CharField(max_length=7, default="#066fd1")
    position = models.CharField(
        max_length=5, choices=[("right", _("Right")), ("left", _("Left"))], default="right"
    )
    title = models.CharField(max_length=60, default="Chat with us")
    greeting = models.CharField(max_length=300, blank=True, default="Hi! How can we help you today?")
    launcher_text = models.CharField(max_length=40, blank=True)
    prechat_enabled = models.BooleanField(default=True)
    prechat_fields = models.JSONField(
        default=dict, blank=True
    )  # {"name": "required", "email": "optional", ...}
    offline_message = models.CharField(
        max_length=300, blank=True, default="We are away right now. Leave a message and we will reply soon."
    )
    show_agent_names = models.BooleanField(default=True)
    language = models.CharField(max_length=5, blank=True, help_text="Empty = the visitor's browser language")

    PRECHAT_FIELDS = ("name", "email", "mobile")

    def __str__(self) -> str:
        return f"Widget {self.key}"

    def prechat(self) -> dict:
        stored = self.prechat_fields or {}
        defaults = {"name": "required", "email": "optional", "mobile": "off"}
        return {key: stored.get(key, defaults[key]) for key in self.PRECHAT_FIELDS}

    def allows_origin(self, origin: str) -> bool:
        """Empty list = any website. Entries are hosts (example.com also allows www.example.com
        and other subdomains)."""
        domains = [d.strip().lower() for d in self.allowed_domains or [] if d.strip()]
        if not domains:
            return True
        from urllib.parse import urlsplit

        host = (urlsplit(origin).hostname or "").lower()
        return any(host == d or host.endswith("." + d) for d in domains)


class Visitor(TenantModel):
    """Someone on a website with the chat widget. Known by a random token kept in their browser."""

    widget = models.ForeignKey(WebWidget, on_delete=models.CASCADE, related_name="visitors")
    token_hash = models.CharField(max_length=64, unique=True)
    contact = models.ForeignKey(
        "crm.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="visitors"
    )
    name = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    mobile = models.CharField(max_length=30, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    language = models.CharField(max_length=20, blank=True)
    current_url = models.URLField(max_length=1000, blank=True)
    current_title = models.CharField(max_length=255, blank=True)
    referrer = models.URLField(max_length=1000, blank=True)
    pages_viewed = models.PositiveIntegerField(default=0)
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-last_seen_at"]

    def __str__(self) -> str:
        return self.name or f"Visitor {str(self.public_id)[:8]}"

    @property
    def browser(self) -> str:
        ua = self.user_agent or ""
        label = next(
            (
                name
                for needle, name in (
                    ("Edg/", "Edge"),
                    ("OPR/", "Opera"),
                    ("SamsungBrowser", "Samsung Internet"),
                    ("Firefox/", "Firefox"),
                    ("Chrome/", "Chrome"),
                    ("Safari/", "Safari"),
                )
                if needle in ua
            ),
            "",
        )
        system = next(
            (
                name
                for key, name in (
                    ("Android", "Android"),
                    ("iPhone", "iPhone"),
                    ("iPad", "iPad"),
                    ("Windows", "Windows"),
                    ("Mac OS", "macOS"),
                    ("Linux", "Linux"),
                )
                if key in ua
            ),
            "",
        )
        return " · ".join(part for part in (label, system) if part)
