"""Plans, companies (tenants), their settings and subscriptions."""

import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel

# Feature switches a plan can turn on (Plan.features = {"whatsapp": true, ...}).
# Modules check them with company.has_feature("whatsapp") as they are built.
FEATURES = {
    "website_chat": _("Website chat"),
    "sms": _("SMS"),
    "email": _("Email"),
    "whatsapp": _("WhatsApp"),
    "messenger": _("Messenger"),
    "instagram": _("Instagram"),
    "telegram": _("Telegram"),
    "campaigns": _("Campaigns"),
    "automation": _("Automation"),
    "helpdesk": _("Helpdesk tickets"),
    "sales": _("Sales pipeline"),
    "api": _("API and webhooks"),
}

LIMIT_LABELS = {
    "max_users": _("Users"),
    "max_channels": _("Channels"),
    "max_contacts": _("Contacts"),
    "monthly_messages": _("Messages a month"),
    "storage_mb": _("Storage (MB)"),
}


class Plan(TimeStampedModel):
    """A package root sells. Limits apply to every company on the plan (root can override per company)."""

    name = models.CharField(max_length=100)
    code = models.SlugField(max_length=50, unique=True)
    price_monthly = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    price_yearly = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    max_users = models.PositiveIntegerField(default=5)
    max_channels = models.PositiveIntegerField(default=3)
    max_contacts = models.PositiveIntegerField(default=1000)
    monthly_messages = models.PositiveIntegerField(default=10000)
    storage_mb = models.PositiveIntegerField(default=1024)
    features = models.JSONField(default=dict, blank=True, help_text='Feature flags, e.g. {"campaigns": true}')
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    LIMIT_FIELDS = ("max_users", "max_channels", "max_contacts", "monthly_messages", "storage_mb")

    class Meta:
        ordering = ["sort_order", "name"]

    def __str__(self) -> str:
        return self.name

    @property
    def feature_labels(self) -> list:
        return [label for key, label in FEATURES.items() if (self.features or {}).get(key)]


class Company(TimeStampedModel):
    """A business using the CRM (a tenant). Created by root."""

    class Status(models.TextChoices):
        TRIAL = "trial", _("Trial")
        ACTIVE = "active", _("Active")
        SUSPENDED = "suspended", _("Suspended")
        EXPIRED = "expired", _("Expired")
        CLOSED = "closed", _("Closed")

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=60, unique=True)
    business_type = models.CharField(max_length=100, blank=True)
    email = models.EmailField()
    phone = models.CharField(max_length=30)
    address = models.TextField(blank=True)
    country = models.CharField(max_length=2, default="BD")
    timezone = models.CharField(max_length=64, default="Asia/Dhaka")
    language = models.CharField(max_length=5, choices=settings.LANGUAGES, default="en")
    logo = models.ImageField(upload_to="company_logos/", blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.TRIAL, db_index=True)
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="companies")
    limit_overrides = models.JSONField(default=dict, blank=True)
    root_notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    suspended_reason = models.CharField(max_length=255, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    # Users of a company in these states may log in.
    LOGIN_STATUSES = (Status.TRIAL, Status.ACTIVE)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "companies"

    def __str__(self) -> str:
        return self.name

    def limit(self, name: str) -> int:
        """A plan limit with this company's override, e.g. company.limit("max_users")."""
        if name not in Plan.LIMIT_FIELDS:
            raise ValueError(f"Unknown limit {name}")
        override = self.limit_overrides.get(name)
        return int(override) if override is not None else getattr(self.plan, name)

    def has_feature(self, name: str) -> bool:
        overrides = self.limit_overrides.get("features", {})
        if name in overrides:
            return bool(overrides[name])
        return bool(self.plan.features.get(name, False))

    @property
    def seat_limit(self) -> int:
        return self.limit("max_users")

    @property
    def current_subscription(self):
        """The newest subscription (cached on the object)."""
        if not hasattr(self, "_current_subscription"):
            self._current_subscription = self.subscriptions.select_related("plan").first()
        return self._current_subscription

    @property
    def owner(self):
        return self.users.filter(is_owner=True).order_by("date_joined").first()

    @property
    def can_log_in(self) -> bool:
        return self.status in self.LOGIN_STATUSES

    def deletion_date(self, retention_days: int):
        """When a closed company's data is deleted (None if it is not closed)."""
        from datetime import timedelta

        return self.closed_at + timedelta(days=retention_days) if self.closed_at else None


def default_business_hours() -> dict:
    """Sunday to Thursday 10:00-18:00; Friday and Saturday closed."""
    day = [["10:00", "18:00"]]
    return {"sun": day, "mon": day, "tue": day, "wed": day, "thu": day, "fri": [], "sat": []}


class CompanySettings(TimeStampedModel):
    class AutoAssign(models.TextChoices):
        MANUAL = "manual", _("Manual")
        ROUND_ROBIN = "round_robin", _("Round-robin")
        LEAST_BUSY = "least_busy", _("Least busy")

    company = models.OneToOneField(Company, on_delete=models.CASCADE, related_name="settings")
    business_hours = models.JSONField(default=default_business_hours)
    holidays = models.JSONField(default=list, blank=True)
    auto_assign_mode = models.CharField(max_length=20, choices=AutoAssign.choices, default=AutoAssign.MANUAL)
    auto_assign_online_only = models.BooleanField(default=True)
    auto_assign_sticky = models.BooleanField(default=True)
    unassigned_alert_minutes = models.PositiveIntegerField(default=10)
    reopen_hours = models.PositiveIntegerField(default=24)
    away_message = models.TextField(blank=True)
    welcome_message = models.TextField(blank=True)
    require_2fa = models.BooleanField(default=False)
    ticket_prefix = models.CharField(max_length=10, default="TCK")
    idle_resolve_hours = models.PositiveIntegerField(
        default=0, help_text="Resolve conversations the customer left unanswered this long; 0 = never"
    )
    csat_on_tickets = models.BooleanField(default=True)
    csat_on_conversations = models.BooleanField(default=False)
    csat_question = models.CharField(max_length=300, blank=True)
    default_country_code = models.CharField(max_length=5, default="880")
    appearance = models.JSONField(
        default=dict, blank=True, help_text="Default look for the company's users (apps.core.theme)"
    )

    class Meta:
        verbose_name_plural = "company settings"

    def __str__(self) -> str:
        return f"Settings of {self.company}"


class Subscription(TimeStampedModel):
    class Status(models.TextChoices):
        TRIAL = "trial", _("Trial")
        ACTIVE = "active", _("Active")
        PAST_DUE = "past_due", _("Past due")
        EXPIRED = "expired", _("Expired")
        CANCELLED = "cancelled", _("Cancelled")

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="subscriptions")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.TRIAL)
    trial_ends_at = models.DateTimeField(null=True, blank=True)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    grace_days = models.PositiveIntegerField(default=7)
    price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    auto_renew = models.BooleanField(default=False)
    note = models.CharField(max_length=255, blank=True, help_text="Root's note, e.g. paid by bank transfer")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-starts_at", "-id"]

    def __str__(self) -> str:
        return f"{self.company} · {self.plan} · {self.get_status_display()}"

    @property
    def is_trial(self) -> bool:
        return self.status == self.Status.TRIAL

    def expires_at(self):
        """When the company is blocked: the end date plus the grace days (None = never)."""
        from datetime import timedelta

        return self.ends_at + timedelta(days=self.grace_days) if self.ends_at else None
