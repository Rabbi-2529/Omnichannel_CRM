"""CRM base (phase 4): contacts and their channel identities, accounts (customer organisations),
tags, custom fields, segments (saved filters), imports, tasks and the activity timeline.

Every table is a TenantModel: it has a company and a public_id; read it with
Model.objects.for_company(company).
"""

import uuid

from django.conf import settings
from django.core.files.storage import storages
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from apps.core.models import TenantManager, TenantModel, TenantQuerySet


def private_storage():
    return storages["private"]


def import_upload_path(instance, filename: str) -> str:
    return f"imports/{instance.company_id}/{uuid.uuid4().hex}/{filename[-100:]}"


class Tag(TenantModel):
    COLORS = [
        "blue",
        "azure",
        "indigo",
        "purple",
        "pink",
        "red",
        "orange",
        "yellow",
        "lime",
        "green",
        "teal",
        "cyan",
    ]

    name = models.CharField(max_length=60)
    color = models.CharField(max_length=20, default="blue")

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="uniq_tag_name")]

    def __str__(self) -> str:
        return self.name


class CustomField(TenantModel):
    """An extra detail a company keeps on its contacts or accounts. Values live in the record's
    custom_fields JSON under `key`."""

    class Entity(models.TextChoices):
        CONTACT = "contact", _("Contacts")
        ACCOUNT = "account", _("Accounts")

    class Type(models.TextChoices):
        TEXT = "text", _("Text")
        LONG_TEXT = "long_text", _("Long text")
        NUMBER = "number", _("Number")
        DATE = "date", _("Date")
        CHOICE = "choice", _("One of a list")
        CHECKBOX = "checkbox", _("Yes / no")
        URL = "url", _("Web address")

    entity = models.CharField(max_length=10, choices=Entity.choices, default=Entity.CONTACT)
    label = models.CharField(max_length=100)
    key = models.SlugField(max_length=50)
    field_type = models.CharField(max_length=20, choices=Type.choices, default=Type.TEXT)
    choices = models.JSONField(default=list, blank=True)
    is_required = models.BooleanField(default=False)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["entity", "sort_order", "label"]
        constraints = [
            models.UniqueConstraint(fields=["company", "entity", "key"], name="uniq_custom_field_key")
        ]

    def __str__(self) -> str:
        return self.label


class Account(TenantModel):
    """A customer organisation; contacts can belong to one."""

    name = models.CharField(max_length=200)
    industry = models.CharField(max_length=100, blank=True)
    website = models.URLField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="owned_accounts",
    )
    custom_fields = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["name"]
        indexes = [models.Index(fields=["company", "name"], name="account_company_name")]

    def __str__(self) -> str:
        return self.name


class ContactQuerySet(TenantQuerySet):
    def alive(self):
        return self.filter(deleted_at__isnull=True)


class ContactManager(TenantManager.from_queryset(ContactQuerySet)):
    pass


class Contact(TenantModel):
    class Stage(models.TextChoices):
        LEAD = "lead", _("Lead")
        PROSPECT = "prospect", _("Prospect")
        CUSTOMER = "customer", _("Customer")
        INACTIVE = "inactive", _("Inactive")

    class Source(models.TextChoices):
        MANUAL = "manual", _("Added by hand")
        IMPORT = "import", _("Import")
        WEBSITE_CHAT = "website_chat", _("Website chat")
        SMS = "sms", _("SMS")
        EMAIL = "email", _("Email")
        WHATSAPP = "whatsapp", _("WhatsApp")
        MESSENGER = "messenger", _("Messenger")
        INSTAGRAM = "instagram", _("Instagram")
        TELEGRAM = "telegram", _("Telegram")
        API = "api", _("API")

    full_name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=20, blank=True, help_text="E.164, e.g. +8801712345678")
    email = models.EmailField(blank=True)
    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.SET_NULL, related_name="contacts"
    )
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="owned_contacts",
    )
    lifecycle_stage = models.CharField(
        max_length=20, choices=Stage.choices, default=Stage.LEAD, db_index=True
    )
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.MANUAL)
    language = models.CharField(max_length=5, choices=settings.LANGUAGES, blank=True)
    tags = models.ManyToManyField(Tag, blank=True, related_name="contacts")
    custom_fields = models.JSONField(default=dict, blank=True)
    opted_out = models.JSONField(default=list, blank=True, help_text="Channels the contact said no to")
    last_contacted_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    deleted_at = models.DateTimeField(null=True, blank=True)
    merged_into = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    objects = ContactManager()

    class Meta:
        ordering = ["full_name"]
        indexes = [
            models.Index(fields=["company", "mobile"], name="contact_company_mobile"),
            models.Index(fields=["company", "email"], name="contact_company_email"),
            models.Index(fields=["company", "deleted_at", "created_at"], name="contact_company_alive"),
            models.Index(fields=["company", "full_name"], name="contact_company_name"),
        ]

    def __str__(self) -> str:
        return self.full_name

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def initials(self) -> str:
        parts = [p for p in self.full_name.split() if p]
        if not parts:
            return "?"
        return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")).upper()


class ContactIdentity(TenantModel):
    """How a contact is known on one channel (phone, email, Messenger PSID, Telegram chat id, ...).
    Phase 5 links identities to channel accounts; one external id belongs to one contact."""

    class Channel(models.TextChoices):
        PHONE = "phone", _("Phone")
        SMS = "sms", _("SMS")
        EMAIL = "email", _("Email")
        WEBSITE_CHAT = "website_chat", _("Website chat")
        WHATSAPP = "whatsapp", _("WhatsApp")
        MESSENGER = "messenger", _("Messenger")
        INSTAGRAM = "instagram", _("Instagram")
        TELEGRAM = "telegram", _("Telegram")

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="identities")
    channel_type = models.CharField(max_length=20, choices=Channel.choices)
    external_id = models.CharField(max_length=255)
    display_name = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["channel_type", "external_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "channel_type", "external_id"], name="uniq_contact_identity"
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_channel_type_display()}: {self.external_id}"


class Segment(TenantModel):
    """A saved contact filter: a saved view of the contact list now, the audience of campaigns later."""

    name = models.CharField(max_length=100)
    filters = models.JSONField(default=dict, blank=True)
    is_shared = models.BooleanField(default=True, help_text="Everyone in the company sees it")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class ContactImport(TenantModel):
    class Status(models.TextChoices):
        UPLOADED = "uploaded", _("Waiting for column choices")
        QUEUED = "queued", _("Waiting to start")
        RUNNING = "running", _("Importing")
        DONE = "done", _("Finished")
        FAILED = "failed", _("Failed")

    class Duplicates(models.TextChoices):
        SKIP = "skip", _("Skip the row")
        UPDATE = "update", _("Update the existing contact")
        CREATE = "create", _("Add it anyway")

    file = models.FileField(upload_to=import_upload_path, storage=private_storage)
    original_name = models.CharField(max_length=255)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UPLOADED)
    headers = models.JSONField(default=list, blank=True)
    preview = models.JSONField(default=list, blank=True)
    mapping = models.JSONField(default=dict, blank=True, help_text="column number -> field key")
    duplicate_rule = models.CharField(max_length=10, choices=Duplicates.choices, default=Duplicates.SKIP)
    options = models.JSONField(default=dict, blank=True, help_text="tag_ids, owner_id, stage")
    total_rows = models.PositiveIntegerField(default=0)
    processed_rows = models.PositiveIntegerField(default=0)
    created_count = models.PositiveIntegerField(default=0)
    updated_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    error_file = models.FileField(upload_to=import_upload_path, storage=private_storage, blank=True)
    error_message = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.original_name

    @property
    def percent(self) -> int:
        if not self.total_rows:
            return 100 if self.status == self.Status.DONE else 0
        return min(100, round(self.processed_rows * 100 / self.total_rows))

    @property
    def is_finished(self) -> bool:
        return self.status in (self.Status.DONE, self.Status.FAILED)

    def progress(self) -> dict:
        return {
            "id": str(self.public_id),
            "status": self.status,
            "status_label": str(self.get_status_display()),
            "total": self.total_rows,
            "processed": self.processed_rows,
            "created": self.created_count,
            "updated": self.updated_count,
            "skipped": self.skipped_count,
            "failed": self.failed_count,
            "percent": self.percent,
        }


class Task(TenantModel):
    class Status(models.TextChoices):
        OPEN = "open", pgettext_lazy("task status", "Open")
        DONE = "done", _("Done")

    class Priority(models.TextChoices):
        LOW = "low", _("Low")
        NORMAL = "normal", _("Normal")
        HIGH = "high", _("High")

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    remind_at = models.DateTimeField(null=True, blank=True)
    reminded_at = models.DateTimeField(null=True, blank=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="tasks"
    )
    contact = models.ForeignKey(
        Contact, null=True, blank=True, on_delete=models.CASCADE, related_name="tasks"
    )
    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.CASCADE, related_name="tasks"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["status", "due_at", "-created_at"]
        indexes = [
            models.Index(fields=["company", "status", "due_at"], name="task_company_status_due"),
            models.Index(fields=["assigned_to", "status"], name="task_assignee_status"),
            models.Index(
                fields=["remind_at"],
                name="task_reminder_due",
                condition=Q(reminded_at__isnull=True, status="open"),
            ),
        ]

    def __str__(self) -> str:
        return self.title

    @property
    def is_overdue(self) -> bool:
        return self.status == self.Status.OPEN and self.due_at is not None and self.due_at < timezone.now()


class Activity(TenantModel):
    """One line of a timeline: a note, a call, a meeting, an email, or something the system did."""

    class Kind(models.TextChoices):
        NOTE = "note", _("Note")
        CALL = "call", _("Call")
        MEETING = "meeting", _("Meeting")
        EMAIL = "email", _("Email")
        TASK = "task", _("Task")
        SYSTEM = "system", _("Update")

    contact = models.ForeignKey(
        Contact, null=True, blank=True, on_delete=models.CASCADE, related_name="activities"
    )
    account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.CASCADE, related_name="activities"
    )
    task = models.ForeignKey(
        Task, null=True, blank=True, on_delete=models.SET_NULL, related_name="activities"
    )
    deal = models.ForeignKey(
        "sales.Deal", null=True, blank=True, on_delete=models.CASCADE, related_name="activities"
    )
    ticket = models.ForeignKey(
        "tickets.Ticket", null=True, blank=True, on_delete=models.CASCADE, related_name="activities"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.NOTE)
    body = models.TextField(blank=True)
    data = models.JSONField(default=dict, blank=True)
    happened_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-happened_at", "-id"]
        indexes = [
            models.Index(fields=["contact", "-happened_at"], name="activity_contact_time"),
            models.Index(fields=["account", "-happened_at"], name="activity_account_time"),
            models.Index(fields=["deal", "-happened_at"], name="activity_deal_time"),
            models.Index(fields=["ticket", "-happened_at"], name="activity_ticket_time"),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: {self.body[:40]}"
