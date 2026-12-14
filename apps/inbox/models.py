"""Unified inbox (phase 5): conversations, their messages and attachments, what happened to them
(assigned, resolved, ...) and canned replies.

One open conversation per contact per channel account. A message the customer sends to a resolved
conversation reopens it within the company's "reopen" hours; later it starts a new one.
"""

import uuid

from django.conf import settings
from django.core.files.storage import storages
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantModel


def private_storage():
    return storages["private"]


def attachment_path(instance, filename: str) -> str:
    return f"inbox/{instance.company_id}/{timezone.now():%Y/%m}/{uuid.uuid4().hex}/{filename[-120:]}"


class Conversation(TenantModel):
    class Status(models.TextChoices):
        OPEN = "open", _("Open")
        PENDING = "pending", _("Pending")
        SNOOZED = "snoozed", _("Snoozed")
        RESOLVED = "resolved", _("Resolved")

    class Priority(models.TextChoices):
        LOW = "low", _("Low")
        NORMAL = "normal", _("Normal")
        HIGH = "high", _("High")
        URGENT = "urgent", _("Urgent")

    contact = models.ForeignKey("crm.Contact", on_delete=models.CASCADE, related_name="conversations")
    identity = models.ForeignKey(
        "crm.ContactIdentity", null=True, blank=True, on_delete=models.SET_NULL, related_name="conversations"
    )
    channel_account = models.ForeignKey(
        "crm_channels.ChannelAccount", on_delete=models.CASCADE, related_name="conversations"
    )
    visitor = models.ForeignKey(
        "crm_channels.Visitor", null=True, blank=True, on_delete=models.SET_NULL, related_name="conversations"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="conversations",
    )
    team = models.ForeignKey("rbac.Team", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    subject = models.CharField(max_length=255, blank=True)
    tags = models.ManyToManyField("crm.Tag", blank=True, related_name="conversations")
    last_message_at = models.DateTimeField(default=timezone.now)
    last_message_preview = models.CharField(max_length=160, blank=True)
    last_message_direction = models.CharField(max_length=3, blank=True)
    last_inbound_at = models.DateTimeField(null=True, blank=True)
    waiting_since = models.DateTimeField(null=True, blank=True, help_text="Customer waits for a reply")
    first_response_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    snoozed_until = models.DateTimeField(null=True, blank=True)
    unread_count = models.PositiveIntegerField(default=0)
    unassigned_alerted_at = models.DateTimeField(null=True, blank=True)
    away_sent_at = models.DateTimeField(null=True, blank=True)
    bot_state = models.CharField(max_length=20, blank=True, help_text="Where the menu bot is")

    class Meta:
        ordering = ["-last_message_at"]
        indexes = [
            models.Index(fields=["company", "status", "-last_message_at"], name="conv_company_status"),
            models.Index(fields=["company", "assigned_to", "status"], name="conv_company_assignee"),
        ]
        constraints = [
            # Website chat: one per visitor (two visitors may share a contact after a merge, and a
            # visitor must never see another visitor's chat). Other channels: visitor is empty.
            models.UniqueConstraint(
                fields=["contact", "channel_account", "visitor"],
                condition=~Q(status="resolved"),
                nulls_distinct=False,
                name="uniq_open_conversation",
            )
        ]

    def __str__(self) -> str:
        return f"{self.contact} · {self.channel_account}"

    @property
    def is_open(self) -> bool:
        return self.status != self.Status.RESOLVED

    @property
    def first_response_seconds(self) -> int | None:
        if not self.first_response_at:
            return None
        return int((self.first_response_at - self.created_at).total_seconds())


class Message(TenantModel):
    class Direction(models.TextChoices):
        IN = "in", _("Received")
        OUT = "out", _("Sent")

    class Sender(models.TextChoices):
        CONTACT = "contact", _("Customer")
        USER = "user", _("Agent")
        BOT = "bot", _("Bot")
        SYSTEM = "system", _("System")
        API = "api", _("API")

    class Kind(models.TextChoices):
        TEXT = "text", _("Text")
        IMAGE = "image", _("Image")
        AUDIO = "audio", _("Audio")
        VIDEO = "video", _("Video")
        FILE = "file", _("File")
        LOCATION = "location", _("Location")
        TEMPLATE = "template", _("Template")
        NOTE = "note", _("Internal note")
        EMAIL = "email", _("Email")

    class Status(models.TextChoices):
        RECEIVED = "received", _("Received")
        QUEUED = "queued", _("Sending")
        SENT = "sent", _("Sent")
        DELIVERED = "delivered", _("Delivered")
        READ = "read", _("Read")
        FAILED = "failed", _("Not sent")

    STATUS_ORDER = {"queued": 0, "sent": 1, "delivered": 2, "read": 3}

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="messages")
    channel_account = models.ForeignKey(
        "crm_channels.ChannelAccount", on_delete=models.CASCADE, related_name="+"
    )
    direction = models.CharField(max_length=3, choices=Direction.choices)
    sender_type = models.CharField(max_length=10, choices=Sender.choices)
    sender_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.TEXT)
    body = models.TextField(blank=True)
    html = models.TextField(blank=True, help_text="Email only, already made safe")
    payload = models.JSONField(default=dict, blank=True)
    provider_message_id = models.CharField(max_length=255, blank=True)
    client_id = models.CharField(max_length=64, blank=True, help_text="Sent twice by mistake = saved once")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RECEIVED)
    error = models.CharField(max_length=500, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["conversation", "id"], name="message_conversation")]
        constraints = [
            models.UniqueConstraint(
                fields=["channel_account", "provider_message_id"],
                condition=~Q(provider_message_id=""),
                name="uniq_provider_message",
            ),
            models.UniqueConstraint(
                fields=["conversation", "client_id"], condition=~Q(client_id=""), name="uniq_client_message"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.direction} {self.kind}: {self.body[:40]}"

    @property
    def is_note(self) -> bool:
        return self.kind == self.Kind.NOTE

    @property
    def preview(self) -> str:
        if self.body:
            return " ".join(self.body.split())[:160]
        labels = {
            "image": _("Photo"),
            "audio": _("Voice message"),
            "video": _("Video"),
            "file": _("File"),
            "location": _("Location"),
            "template": _("Template"),
        }
        return str(labels.get(self.kind, ""))


class Attachment(TenantModel):
    message = models.ForeignKey(Message, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=attachment_path, storage=private_storage, max_length=255, blank=True)
    mime_type = models.CharField(max_length=100, blank=True)
    size = models.PositiveIntegerField(default=0)
    original_name = models.CharField(max_length=255, blank=True)
    external_ref = models.CharField(max_length=500, blank=True, help_text="Provider media id, fetched later")

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return self.original_name or str(self.public_id)

    @property
    def is_image(self) -> bool:
        return self.mime_type.startswith("image/")

    @property
    def is_audio(self) -> bool:
        return self.mime_type.startswith("audio/")

    @property
    def is_video(self) -> bool:
        return self.mime_type.startswith("video/")


class ConversationEvent(TenantModel):
    """A line in the conversation that is not a message: assigned, resolved, snoozed, ..."""

    class Kind(models.TextChoices):
        CREATED = "created", _("Started")
        ASSIGNED = "assigned", _("Assigned")
        TEAM = "team", _("Team changed")
        STATUS = "status", _("Status changed")
        PRIORITY = "priority", _("Priority changed")
        TAGS = "tags", _("Tags changed")
        TICKET = "ticket", _("Ticket")
        DEAL = "deal", _("Deal")
        CAMPAIGN = "campaign", _("Campaign")
        OPT_OUT = "optout", _("Opt-out")
        AUTOMATION = "automation", _("Automation")
        SURVEY = "survey", _("Survey")

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    data = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["created_at", "id"]

    def __str__(self) -> str:
        return f"{self.kind} {self.data}"


class CannedResponse(TenantModel):
    """A saved reply. Type "/" and its shortcut in the composer to use it."""

    shortcut = models.SlugField(max_length=40, allow_unicode=True)
    title = models.CharField(max_length=100)
    body = models.TextField()
    is_shared = models.BooleanField(default=True, help_text="Everyone in the company can use it")
    team = models.ForeignKey("rbac.Team", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["shortcut"]
        constraints = [models.UniqueConstraint(fields=["company", "shortcut"], name="uniq_canned_shortcut")]

    def __str__(self) -> str:
        return f"/{self.shortcut}"
