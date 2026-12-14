"""Running the platform: company data exports, backups, restore drills and monitoring alerts."""

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantModel, TimeStampedModel


def private_storage():
    from django.core.files.storage import storages

    return storages["private"]


def export_path(instance, filename: str) -> str:
    return f"exports/{instance.company_id}/{instance.public_id}.zip"


class DataExport(TenantModel):
    """Everything a company has, in one zip (asked for by its owner, or by root before closing it)."""

    class Status(models.TextChoices):
        QUEUED = "queued", _("Waiting")
        RUNNING = "running", _("Being made")
        READY = "ready", _("Ready")
        FAILED = "failed", _("Failed")
        EXPIRED = "expired", _("Removed")

    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    by_root = models.BooleanField(default=False)
    include_files = models.BooleanField(default=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    file = models.FileField(upload_to=export_path, storage=private_storage, max_length=255, blank=True)
    size = models.BigIntegerField(default=0)
    counts = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=300, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    downloads = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]

    @property
    def is_ready(self) -> bool:
        return self.status == self.Status.READY and bool(self.file)

    @property
    def is_busy(self) -> bool:
        return self.status in (self.Status.QUEUED, self.Status.RUNNING)

    def filename(self) -> str:
        made = timezone.localtime(self.finished_at or self.created_at)
        return f"{self.company.slug}-data-{made:%Y-%m-%d}.zip"


class Backup(TimeStampedModel):
    """One encrypted backup of the database and the uploaded files."""

    class Status(models.TextChoices):
        RUNNING = "running", _("Running")
        OK = "ok", _("Done")
        FAILED = "failed", _("Failed")
        REMOVED = "removed", _("Removed (older than the keep days)")

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    trigger = models.CharField(max_length=20, default="schedule")  # schedule, root, command
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    file_name = models.CharField(max_length=200, blank=True)
    size = models.BigIntegerField(default=0)
    sha256 = models.CharField(max_length=64, blank=True)
    manifest = models.JSONField(default=dict, blank=True)
    uploaded = models.BooleanField(default=False)  # copied off this server
    upload_error = models.CharField(max_length=300, blank=True)
    error = models.CharField(max_length=500, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]

    @property
    def seconds(self) -> str:
        return f"{self.duration_ms / 1000:.1f}"


class RestoreDrill(TimeStampedModel):
    """Proof that a backup can be brought back: restored into a scratch database and compared."""

    class Status(models.TextChoices):
        RUNNING = "running", _("Running")
        PASSED = "passed", _("Passed")
        FAILED = "failed", _("Failed")

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    backup = models.ForeignKey(
        Backup, null=True, blank=True, on_delete=models.SET_NULL, related_name="drills"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    trigger = models.CharField(max_length=20, default="schedule")
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    details = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=500, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["-created_at"]

    @property
    def seconds(self) -> str:
        return f"{self.duration_ms / 1000:.1f}"


class Alert(TimeStampedModel):
    """A problem the watch job found. One open alert per problem; it closes itself when fixed."""

    class Level(models.TextChoices):
        WARNING = "warning", _("Warning")
        CRITICAL = "critical", _("Critical")

    key = models.CharField(max_length=60)  # disk, queue:inbound, worker:outbound, backup_age, ...
    level = models.CharField(max_length=10, choices=Level.choices, default=Level.WARNING)
    title = models.CharField(max_length=200)
    detail = models.CharField(max_length=500, blank=True)
    last_seen_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["key"],
                condition=models.Q(resolved_at__isnull=True),
                name="ops_one_open_alert_per_key",
            )
        ]

    @property
    def is_open(self) -> bool:
        return self.resolved_at is None


class ProblemReport(TenantModel):
    """“Report a problem”: what a company user ran into. Root answers it on the fix list."""

    class Kind(models.TextChoices):
        BUG = "bug", _("Something does not work")
        IDEA = "idea", _("An idea or wish")
        QUESTION = "question", _("A question")

    class Severity(models.TextChoices):
        BLOCKING = "blocking", _("I cannot do my work")
        ANNOYING = "annoying", _("It works, but badly")
        MINOR = "minor", _("Small thing")

    class Status(models.TextChoices):
        NEW = "new", _("New")
        PLANNED = "planned", _("Being fixed")
        FIXED = "fixed", _("Fixed")
        CLOSED = "closed", _("Closed, no change")

    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.BUG)
    severity = models.CharField(max_length=10, choices=Severity.choices, default=Severity.ANNOYING)
    text = models.TextField()
    page = models.CharField(max_length=300, blank=True)  # the path the report was sent from
    browser = models.CharField(max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NEW)
    reply = models.TextField(blank=True)
    answered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    answered_at = models.DateTimeField(null=True, blank=True)
    fixed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "severity"])]

    @property
    def is_open(self) -> bool:
        return self.status in (self.Status.NEW, self.Status.PLANNED)

    @property
    def is_blocking(self) -> bool:
        return self.kind == self.Kind.BUG and self.severity == self.Severity.BLOCKING


class Pilot(TimeStampedModel):
    """A company trying the CRM before launch. The pilot passes after PILOT_CLEAN_DAYS days of real
    work with no blocking problem (an open blocking report stops the clock; fixing it restarts it)."""

    company = models.OneToOneField("companies.Company", on_delete=models.CASCADE, related_name="pilot")
    started_on = models.DateField()
    ended_on = models.DateField(null=True, blank=True)
    contact_person = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["started_on"]
