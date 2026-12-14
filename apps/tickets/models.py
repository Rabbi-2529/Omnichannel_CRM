"""Helpdesk: tickets with a number per company, categories, SLA policies counted in business
hours, and satisfaction (CSAT) surveys sent after a ticket or conversation is resolved."""

import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.core.models import TenantModel

PRIORITIES = ["urgent", "high", "normal", "low"]


class SlaPolicy(TenantModel):
    """How fast tickets must be answered and solved, per priority.

    targets = {"urgent": {"first": 30, "resolve": 240}, "high": {...}, ...}  (minutes; 0 = no target)
    """

    name = models.CharField(max_length=100)
    business_hours_only = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    targets = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-is_default", "name", "id"]
        verbose_name_plural = "SLA policies"

    def __str__(self) -> str:
        return self.name

    def minutes(self, priority: str, which: str) -> int:
        try:
            return max(0, int((self.targets or {}).get(priority, {}).get(which) or 0))
        except (TypeError, ValueError):
            return 0


class TicketCategory(TenantModel):
    name = models.CharField(max_length=100)
    team = models.ForeignKey(
        "rbac.Team",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="New tickets of this category go to this team",
    )
    sla_policy = models.ForeignKey(
        SlaPolicy, null=True, blank=True, on_delete=models.SET_NULL, related_name="categories"
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "name", "id"]
        verbose_name_plural = "ticket categories"
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="uniq_ticket_category")]

    def __str__(self) -> str:
        return self.name


class Ticket(TenantModel):
    class Status(models.TextChoices):
        OPEN = "open", _("Open")
        PENDING = "pending", _("Waiting for the customer")
        RESOLVED = "resolved", _("Resolved")
        CLOSED = "closed", _("Closed")

    class Priority(models.TextChoices):
        LOW = "low", _("Low")
        NORMAL = "normal", _("Normal")
        HIGH = "high", _("High")
        URGENT = "urgent", _("Urgent")

    class Source(models.TextChoices):
        MANUAL = "manual", _("Added by hand")
        CONVERSATION = "conversation", _("From a conversation")
        AUTOMATION = "automation", _("By an automation rule")
        API = "api", _("Through the API")

    number = models.PositiveIntegerField()
    subject = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    contact = models.ForeignKey(
        "crm.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets"
    )
    conversation = models.ForeignKey(
        "inbox.Conversation", null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets"
    )
    category = models.ForeignKey(
        TicketCategory, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets"
    )
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.NORMAL)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    source = models.CharField(max_length=15, choices=Source.choices, default=Source.MANUAL)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets"
    )
    team = models.ForeignKey("rbac.Team", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    sla_policy = models.ForeignKey(
        SlaPolicy, null=True, blank=True, on_delete=models.SET_NULL, related_name="tickets"
    )
    first_response_due = models.DateTimeField(null=True, blank=True)
    first_response_at = models.DateTimeField(null=True, blank=True)
    resolve_due = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    sla_paused_at = models.DateTimeField(null=True, blank=True, help_text="Waiting for the customer")
    sla_resolve_left = models.IntegerField(
        null=True, blank=True, help_text="Working seconds left to solve it when the timer was paused"
    )
    first_response_breached = models.BooleanField(default=False)
    resolve_breached = models.BooleanField(default=False)
    first_response_warned = models.BooleanField(default=False)
    resolve_warned = models.BooleanField(default=False)
    csat_rating = models.PositiveSmallIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["company", "number"], name="uniq_ticket_number")]
        indexes = [
            models.Index(fields=["company", "status", "priority"], name="ticket_status"),
            models.Index(fields=["status", "first_response_due"], name="ticket_fr_due"),
            models.Index(fields=["status", "resolve_due"], name="ticket_resolve_due"),
        ]

    def __str__(self) -> str:
        return f"#{self.number} {self.subject}"

    @property
    def code(self) -> str:
        company_settings = getattr(self.company, "settings", None)
        prefix = (company_settings.ticket_prefix if company_settings else "") or "TCK"
        return f"{prefix}-{self.number:06d}"

    @property
    def is_active(self) -> bool:
        return self.status in (self.Status.OPEN, self.Status.PENDING)

    @property
    def is_breached(self) -> bool:
        return self.first_response_breached or self.resolve_breached

    def sla_state(self, which: str) -> str:
        """met / breached / paused / due_soon / on_track / none, for one of "first" and "resolve"."""
        now = timezone.now()
        if which == "first":
            due, done, breached = (
                self.first_response_due,
                self.first_response_at,
                self.first_response_breached,
            )
        else:
            due, done, breached = self.resolve_due, self.resolved_at, self.resolve_breached
        if due is None:
            return "none"
        if done is not None:
            return "breached" if done > due else "met"
        if breached:
            return "breached"
        if which == "resolve" and self.sla_paused_at:
            return "paused"  # waiting for the customer: the old due time does not count
        if due <= now:
            return "breached"
        if (due - now).total_seconds() <= 15 * 60:
            return "due_soon"
        return "on_track"


def new_token() -> str:
    return secrets.token_urlsafe(24)


class CsatSurvey(TenantModel):
    """ "How did we do?" sent to the customer after a ticket (or conversation) is resolved."""

    token = models.CharField(max_length=64, unique=True, default=new_token)
    ticket = models.ForeignKey(
        Ticket, null=True, blank=True, on_delete=models.CASCADE, related_name="surveys"
    )
    conversation = models.ForeignKey(
        "inbox.Conversation", null=True, blank=True, on_delete=models.SET_NULL, related_name="surveys"
    )
    contact = models.ForeignKey(
        "crm.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="surveys"
    )
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    sent_via = models.CharField(max_length=20, blank=True)
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    comment = models.TextField(blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"CSAT {self.rating or '-'}"
