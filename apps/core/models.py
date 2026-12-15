"""Base models used by every app, and the audit log."""

import uuid

from django.conf import settings
from django.db import models

from .crypto import EncryptedTextField


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class TenantQuerySet(models.QuerySet):
    def for_company(self, company):
        """Rows of one company only.

        Passing None is always a bug, so it raises instead of returning every row."""
        if company is None:
            raise ValueError("for_company() needs a company, got None")
        company_id = company if isinstance(company, int) else company.pk
        return self.filter(company_id=company_id)


class TenantManager(models.Manager.from_queryset(TenantQuerySet)):
    pass


class TenantModel(TimeStampedModel):
    """Base for every table a company owns.

    - `company` is required: rows never exist without an owner company.
    - `public_id` is what URLs show, never the numeric primary key.
    - Read rows with `Model.objects.for_company(request.company)`.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    company = models.ForeignKey(
        "companies.Company",
        on_delete=models.CASCADE,
        related_name="%(app_label)s_%(class)s_set",
    )

    objects = TenantManager()

    class Meta:
        abstract = True


class AuditLog(models.Model):
    """Who did what, when, from where. Written by apps.core.audit.log()."""

    company = models.ForeignKey(
        "companies.Company", null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs"
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    impersonator = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    action = models.CharField(max_length=100, db_index=True)
    object_type = models.CharField(max_length=100, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    object_repr = models.CharField(max_length=255, blank=True)
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company", "-created_at"], name="audit_company_time")]

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action} {self.object_repr}"


class PlatformSettings(TimeStampedModel):
    """Platform-wide settings root edits in the root panel (one row, pk=1).

    Read them with apps.core.platform.get_platform_settings() (cached). Secrets are encrypted.
    Payment gateways (bKash, SSLCommerz) and the invoice header arrived with billing (Phase 10).
    """

    brand_name = models.CharField(max_length=100, blank=True, help_text="Empty = BRAND_NAME from .env")
    # Public files (media/platform/): every visitor sees them, even before logging in.
    logo = models.ImageField(upload_to="platform/", blank=True)
    logo_has_name = models.BooleanField(default=False, help_text="The logo already shows the name")
    favicon = models.ImageField(upload_to="platform/", blank=True)
    support_email = models.EmailField(blank=True)
    support_phone = models.CharField(max_length=30, blank=True)

    smtp_host = models.CharField(max_length=255, blank=True, help_text="Empty = EMAIL_URL from .env")
    smtp_port = models.PositiveIntegerField(default=587)
    smtp_username = models.CharField(max_length=255, blank=True)
    smtp_password = EncryptedTextField(blank=True)
    smtp_security = models.CharField(
        max_length=10, choices=[("tls", "STARTTLS"), ("ssl", "SSL/TLS"), ("none", "None")], default="tls"
    )
    from_email = models.CharField(max_length=255, blank=True)

    sms_api_url = models.URLField(blank=True)
    sms_api_key = EncryptedTextField(blank=True)
    sms_sender_id = models.CharField(max_length=30, blank=True)

    # One Meta app for WhatsApp, Messenger and Instagram of every company (apps/channels/meta_app.py).
    meta_app_id = models.CharField(max_length=50, blank=True, help_text="Empty = META_APP_ID from .env")
    meta_app_secret = EncryptedTextField(blank=True)

    # Online payment (Phase 10). Sandbox = the gateway's test system: no real money moves.
    bkash_enabled = models.BooleanField(default=False)
    bkash_sandbox = models.BooleanField(default=True)
    bkash_app_key = models.CharField(max_length=255, blank=True)
    bkash_app_secret = EncryptedTextField(blank=True)
    bkash_username = models.CharField(max_length=255, blank=True)
    bkash_password = EncryptedTextField(blank=True)
    sslcommerz_enabled = models.BooleanField(default=False)
    sslcommerz_sandbox = models.BooleanField(default=True)
    sslcommerz_store_id = models.CharField(max_length=255, blank=True)
    sslcommerz_store_password = EncryptedTextField(blank=True)
    invoice_from = models.TextField(
        blank=True, help_text="Who the invoices come from: name, address, VAT / BIN number (one per line)"
    )
    grace_days = models.PositiveIntegerField(
        default=7, help_text="Days a company can still work after its paid period ends"
    )

    default_trial_days = models.PositiveIntegerField(default=14)
    closed_retention_days = models.PositiveIntegerField(
        default=30, help_text="Days a closed company's data is kept before it is deleted"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        verbose_name_plural = "platform settings"

    def __str__(self) -> str:
        return "Platform settings"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)
        from .platform import clear_cache

        clear_cache()
