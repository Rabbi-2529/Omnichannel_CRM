"""Campaigns: one message (SMS, WhatsApp template or email) to many contacts, sent in the
background on its own queue, with opt-outs and a status per recipient."""

import base64
import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantModel

CAMPAIGN_CHANNELS = ("sms", "whatsapp", "email")


class Campaign(TenantModel):
    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        SCHEDULED = "scheduled", _("Scheduled")
        PREPARING = "preparing", _("Getting ready")
        RUNNING = "running", _("Sending")
        PAUSED = "paused", _("Paused")
        DONE = "done", _("Sent")
        CANCELLED = "cancelled", _("Cancelled")

    class Audience(models.TextChoices):
        ALL = "all", _("All contacts")
        SEGMENT = "segment", _("A saved view of contacts")
        TAG = "tag", _("Contacts with a tag")

    name = models.CharField(max_length=150)
    # RESTRICT, not PROTECT: a used channel cannot be deleted alone, but a company can be.
    channel_account = models.ForeignKey(
        "crm_channels.ChannelAccount", on_delete=models.RESTRICT, related_name="campaigns"
    )
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.ALL)
    segment = models.ForeignKey(
        "crm.Segment", null=True, blank=True, on_delete=models.SET_NULL, related_name="campaigns"
    )
    tag = models.ForeignKey("crm.Tag", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    audience_snapshot = models.JSONField(default=dict, blank=True, help_text="The filters used when sent")
    subject = models.CharField(max_length=200, blank=True, help_text="Email only")
    body = models.TextField(blank=True)
    template = models.ForeignKey(
        "crm_channels.MessageTemplate", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    template_variables = models.JSONField(default=list, blank=True)
    add_optout_link = models.BooleanField(default=True)
    rate_per_minute = models.PositiveIntegerField(default=300)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.CharField(max_length=500, blank=True)
    recipients_count = models.PositiveIntegerField(default=0)
    sent_count = models.PositiveIntegerField(default=0)
    delivered_count = models.PositiveIntegerField(default=0)
    read_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    replied_count = models.PositiveIntegerField(default=0)
    optout_count = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["status", "scheduled_at"], name="campaign_due")]

    def __str__(self) -> str:
        return self.name

    @property
    def channel_type(self) -> str:
        return self.channel_account.type

    @property
    def is_editable(self) -> bool:
        return self.status in (self.Status.DRAFT, self.Status.SCHEDULED)

    @property
    def is_active(self) -> bool:
        return self.status in (self.Status.PREPARING, self.Status.RUNNING)

    @property
    def to_send(self) -> int:
        return max(0, self.recipients_count - self.skipped_count)

    @property
    def done_count(self) -> int:
        return self.sent_count + self.failed_count

    @property
    def progress(self) -> int:
        total = self.to_send
        return 100 if not total else min(100, round(self.done_count * 100 / total))


def short_id(value: uuid.UUID) -> str:
    """A uuid in 22 characters (for links inside SMS)."""
    return base64.urlsafe_b64encode(value.bytes).decode().rstrip("=")


def from_short_id(text: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(bytes=base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except (ValueError, TypeError):
        return None


class CampaignRecipient(TenantModel):
    class Status(models.TextChoices):
        PENDING = "pending", _("Waiting")
        SENDING = "sending", _("Sending")
        SENT = "sent", _("Sent")
        DELIVERED = "delivered", _("Delivered")
        READ = "read", _("Read")
        FAILED = "failed", _("Not sent")
        SKIPPED = "skipped", _("Skipped")

    class Skip(models.TextChoices):
        OPTED_OUT = "opted_out", _("Said no to messages")
        NO_ADDRESS = "no_address", _("No number or email")
        DUPLICATE = "duplicate", _("Same number or email as another contact")

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="recipients")
    contact = models.ForeignKey("crm.Contact", null=True, on_delete=models.SET_NULL, related_name="+")
    address = models.CharField(max_length=255, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    skip_reason = models.CharField(max_length=12, choices=Skip.choices, blank=True)
    error = models.CharField(max_length=300, blank=True)
    provider_message_id = models.CharField(max_length=255, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    opted_out_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(fields=["campaign", "contact"], name="uniq_campaign_contact"),
        ]
        indexes = [
            models.Index(fields=["campaign", "status"], name="recipient_status"),
            models.Index(fields=["provider_message_id"], name="recipient_provider_id"),
            models.Index(fields=["contact", "sent_at"], name="recipient_contact_sent"),
        ]

    def __str__(self) -> str:
        return f"{self.address} {self.status}"

    @property
    def short_id(self) -> str:
        return short_id(self.public_id)


class OptOut(TenantModel):
    """A contact said no to campaign messages on one kind of channel."""

    class Reason(models.TextChoices):
        KEYWORD = "keyword", _("Replied STOP")
        LINK = "link", _("Used the unsubscribe link")
        MANUAL = "manual", _("Set by hand")

    contact = models.ForeignKey("crm.Contact", on_delete=models.CASCADE, related_name="optouts")
    channel_type = models.CharField(max_length=20)
    address = models.CharField(max_length=255, blank=True)
    reason = models.CharField(max_length=10, choices=Reason.choices, default=Reason.MANUAL)
    campaign = models.ForeignKey(Campaign, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["contact", "channel_type"], name="uniq_optout_channel"),
        ]

    def __str__(self) -> str:
        return f"{self.contact_id} {self.channel_type}"
