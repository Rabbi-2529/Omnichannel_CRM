"""Billing (Phase 10): monthly usage counters, invoices, payments and expiry reminders.

Plans and subscriptions themselves live in apps.companies. A paid invoice becomes a Subscription
row (one row per paid period), so the revenue reports of Phase 9 keep working unchanged.
"""

import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel


class UsageCounter(models.Model):
    """How much of a monthly limit a company used, e.g. messages sent in December 2026.

    `month` is the first day of the month in the company's time zone. The value only changes with
    one atomic UPDATE (apps.billing.limits), so two agents replying at the same second cannot
    both take the last message of the month."""

    class Metric(models.TextChoices):
        MESSAGES_OUT = "messages_out", _("Messages sent")

    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="usage_counters")
    month = models.DateField()
    metric = models.CharField(max_length=30, choices=Metric.choices)
    value = models.BigIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["company", "month", "metric"], name="usage_counter_unique")
        ]

    def __str__(self) -> str:
        return f"{self.company_id} {self.month:%Y-%m} {self.metric}={self.value}"


class InvoiceCounter(models.Model):
    """The last invoice number used in a year (INV-2026-00001, INV-2026-00002, ...)."""

    year = models.PositiveIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)

    def __str__(self) -> str:
        return f"{self.year}: {self.last}"


class Invoice(TimeStampedModel):
    class Kind(models.TextChoices):
        NEW = "new", _("New paid period")
        RENEWAL = "renewal", _("Renewal")
        CHANGE = "change", _("Plan change")

    class Status(models.TextChoices):
        OPEN = "open", _("To pay")
        PAID = "paid", _("Paid")
        VOID = "void", _("Cancelled")

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="invoices")
    number = models.CharField(max_length=30, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    plan = models.ForeignKey("companies.Plan", on_delete=models.PROTECT, related_name="+")
    months = models.PositiveSmallIntegerField(default=1)
    lines = models.JSONField(default=list, help_text='[{"text": "...", "amount": "1500.00"}]')
    subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    credit = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    credit_parts = models.JSONField(
        default=list, blank=True, help_text="Unused paid time taken off this invoice"
    )
    extra_days = models.PositiveIntegerField(default=0, help_text="Days added for credit beyond the price")
    currency = models.CharField(max_length=3, default="BDT")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN, db_index=True)
    issued_at = models.DateTimeField()
    due_date = models.DateField()
    paid_at = models.DateTimeField(null=True, blank=True)
    period_start = models.DateTimeField(null=True, blank=True)
    period_end = models.DateTimeField(null=True, blank=True)
    subscription = models.ForeignKey(
        "companies.Subscription", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    bill_to = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-issued_at", "-id"]
        indexes = [models.Index(fields=["company", "status"], name="invoice_company_status")]

    def __str__(self) -> str:
        return self.number

    @property
    def is_open(self) -> bool:
        return self.status == self.Status.OPEN


class Payment(TimeStampedModel):
    class Gateway(models.TextChoices):
        BKASH = "bkash", "bKash"
        SSLCOMMERZ = "sslcommerz", _("Card, mobile banking (SSLCommerz)")
        MANUAL = "manual", _("Recorded by root")
        CREDIT = "credit", _("Unused time")

    class Status(models.TextChoices):
        PENDING = "pending", _("Waiting")
        SUCCEEDED = "succeeded", _("Paid")
        FAILED = "failed", _("Failed")
        CANCELLED = "cancelled", _("Cancelled")

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="payments")
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="payments")
    gateway = models.CharField(max_length=12, choices=Gateway.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default="BDT")
    tran_id = models.CharField(max_length=40, unique=True, help_text="Our reference, sent to the gateway")
    gateway_ref = models.CharField(max_length=100, blank=True, db_index=True, help_text="bKash paymentID")
    transaction_id = models.CharField(
        max_length=100, blank=True, help_text="bKash trxID, bank reference, ..."
    )
    method = models.CharField(max_length=60, blank=True, help_text="e.g. VISA, bKash, bank transfer")
    raw = models.JSONField(default=dict, blank=True, help_text="What the gateway answered (no secrets)")
    error = models.CharField(max_length=300, blank=True)
    note = models.CharField(max_length=255, blank=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.tran_id} {self.gateway} {self.amount} {self.status}"


class BillingReminder(models.Model):
    """One reminder sent before a period ends (7, 3 and 1 days before), so none goes out twice."""

    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="+")
    subscription = models.ForeignKey("companies.Subscription", on_delete=models.CASCADE, related_name="+")
    days_before = models.SmallIntegerField(help_text="0 = the period ended (grace notice)")
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["subscription", "days_before"], name="billing_reminder_once")
        ]

    def __str__(self) -> str:
        return f"{self.subscription_id}: {self.days_before} days before"
