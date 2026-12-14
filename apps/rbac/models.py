import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from apps.core.models import TenantModel, TimeStampedModel

from .permissions import COMPANY, DEFAULT_ROLE_NAMES, ROLE_LABELS, ROOT


class Permission(models.Model):
    """One permission code. Filled from apps/rbac/permissions.py; do not edit by hand."""

    LEVEL_CHOICES = [(ROOT, "Root"), (COMPANY, "Company")]

    code = models.CharField(max_length=100, unique=True)
    label = models.CharField(max_length=200)
    group = models.CharField(max_length=100)
    level = models.CharField(max_length=10, choices=LEVEL_CHOICES)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["level", "sort_order"]

    def __str__(self) -> str:
        return self.code


class Role(TimeStampedModel):
    """A set of permissions. company = None means a root role (root staff)."""

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    company = models.ForeignKey(
        "companies.Company", null=True, blank=True, on_delete=models.CASCADE, related_name="roles"
    )
    name = models.CharField(max_length=100)
    key = models.SlugField(
        max_length=50, blank=True, help_text="owner / admin / manager / agent / super_admin"
    )
    is_system = models.BooleanField(default=False, help_text="System roles cannot be deleted")
    permissions = models.ManyToManyField(Permission, blank=True, related_name="roles")

    class Meta:
        ordering = ["company_id", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "name"], condition=Q(company__isnull=False), name="uniq_company_role_name"
            ),
            models.UniqueConstraint(
                fields=["name"], condition=Q(company__isnull=True), name="uniq_root_role_name"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def display_name(self) -> str:
        """The name to show: translated while a system role still has its default name."""
        if self.is_system and self.key in ROLE_LABELS and self.name == DEFAULT_ROLE_NAMES.get(self.key):
            return str(ROLE_LABELS[self.key])
        return self.name

    @property
    def level(self) -> str:
        return ROOT if self.company_id is None else COMPANY


class Team(TenantModel):
    name = models.CharField(max_length=100)
    lead = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    members = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="teams")
    auto_assign = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]
        constraints = [models.UniqueConstraint(fields=["company", "name"], name="uniq_team_name")]

    def __str__(self) -> str:
        return self.name
