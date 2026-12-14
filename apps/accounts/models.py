"""Users (root and company), invitations and the login log."""

import hashlib
import uuid

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models import Q
from django.utils import timezone as dj_timezone
from django.utils.crypto import salted_hmac
from django.utils.translation import gettext_lazy as _

from apps.core.models import TimeStampedModel

# Notification choices of My profile (User.notification_prefs); missing keys use these.
NOTIFICATION_DEFAULTS = {
    "sound": True,
    "desktop": True,
    "email_task_assigned": True,
    "email_task_reminder": True,
}


class UserManager(BaseUserManager):
    use_in_migrations = True

    @classmethod
    def normalize_email(cls, email):
        return (email or "").strip().lower()

    def get_by_natural_key(self, email):
        return self.get(email__iexact=self.normalize_email(email))

    def _create(self, email, password, **fields):
        if not email:
            raise ValueError("Users need an email")
        user = self.model(email=self.normalize_email(email), **fields)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.full_clean(exclude=["password", "avatar"])
        user.save(using=self._db)
        return user

    def create_root_user(self, email, full_name, password=None, role=None, **fields):
        fields.setdefault("status", User.Status.ACTIVE)
        return self._create(email, password, full_name=full_name, level=User.Level.ROOT, role=role, **fields)

    def create_company_user(self, company, email, full_name, role, password=None, **fields):
        return self._create(
            email,
            password,
            full_name=full_name,
            level=User.Level.COMPANY,
            company=company,
            role=role,
            **fields,
        )

    # Django's createsuperuser command: a root Super Admin who may also open /django-admin/.
    def create_superuser(self, email, password=None, **fields):
        from apps.rbac.services import get_or_create_root_roles

        fields.setdefault("full_name", email.split("@")[0])
        fields.setdefault("is_staff", True)
        fields.setdefault("is_superuser", True)
        role = get_or_create_root_roles()["super_admin"]
        full_name = fields.pop("full_name")
        return self.create_root_user(email, full_name, password=password, role=role, **fields)

    def create_user(self, email, password=None, **fields):
        raise NotImplementedError("Use create_root_user() or create_company_user()")


class User(AbstractBaseUser, PermissionsMixin):
    class Level(models.TextChoices):
        ROOT = "root", _("Root")
        COMPANY = "company", _("Company")

    class Status(models.TextChoices):
        INVITED = "invited", _("Invited")
        ACTIVE = "active", _("Active")
        INACTIVE = "inactive", _("Inactive")

    class Availability(models.TextChoices):
        ONLINE = "online", _("Online")
        AWAY = "away", _("Away")
        OFFLINE = "offline", _("Offline")

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    mobile = models.CharField(max_length=30, blank=True)
    avatar = models.ImageField(upload_to="avatars/", blank=True)
    level = models.CharField(max_length=10, choices=Level.choices, default=Level.COMPANY, db_index=True)
    company = models.ForeignKey(
        "companies.Company", null=True, blank=True, on_delete=models.CASCADE, related_name="users"
    )
    role = models.ForeignKey(
        "rbac.Role", null=True, blank=True, on_delete=models.SET_NULL, related_name="users"
    )
    is_owner = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    must_change_password = models.BooleanField(default=False)
    language = models.CharField(
        max_length=5, choices=settings.LANGUAGES, blank=True, help_text="Empty = company's"
    )
    timezone = models.CharField(max_length=64, blank=True, help_text="Empty = company's")
    max_open_chats = models.PositiveSmallIntegerField(default=10)
    availability = models.CharField(max_length=10, choices=Availability.choices, default=Availability.ONLINE)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    session_version = models.PositiveIntegerField(default=0, help_text="Raised to log out every device")
    appearance = models.JSONField(
        default=dict, blank=True, help_text="Own look: mode, color, sidebar, radius (apps.core.theme)"
    )
    notification_prefs = models.JSONField(
        default=dict, blank=True, help_text="sound, desktop, email_task_assigned, email_task_reminder"
    )
    created_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    is_staff = models.BooleanField(default=False, help_text="May open /django-admin/ (developers only)")
    date_joined = models.DateTimeField(default=dj_timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    objects = UserManager()

    class Meta:
        ordering = ["full_name"]
        constraints = [
            models.CheckConstraint(
                condition=(Q(level="root") & Q(company__isnull=True))
                | (Q(level="company") & Q(company__isnull=False)),
                name="user_level_matches_company",
            ),
        ]

    def __str__(self) -> str:
        return self.full_name or self.email

    # --- state ---------------------------------------------------------------------------------
    @property
    def is_active(self) -> bool:  # used by Django's login checks: only active users may log in
        return self.status == self.Status.ACTIVE

    @property
    def is_root_user(self) -> bool:
        return self.level == self.Level.ROOT

    @property
    def is_company_user(self) -> bool:
        return self.level == self.Level.COMPANY

    @property
    def initials(self) -> str:
        parts = [p for p in self.full_name.split() if p]
        if not parts:
            return self.email[:2].upper()
        return (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")).upper()

    def get_full_name(self) -> str:
        return self.full_name

    def get_short_name(self) -> str:
        return self.full_name.split(" ")[0] if self.full_name else self.email

    # --- permissions ---------------------------------------------------------------------------
    def permission_codes(self) -> frozenset:
        if not hasattr(self, "_perm_codes"):
            from apps.rbac.services import user_permission_codes

            self._perm_codes = user_permission_codes(self)
        return self._perm_codes

    def can(self, code: str) -> bool:
        return code in self.permission_codes()

    def notification_settings(self) -> dict:
        """How notifications reach this user: stored choices over the defaults."""
        stored = self.notification_prefs or {}
        return {key: bool(stored.get(key, default)) for key, default in NOTIFICATION_DEFAULTS.items()}

    def wants(self, key: str) -> bool:
        return self.notification_settings().get(key, False)

    def requires_2fa(self) -> bool:
        if self.is_root_user:
            return settings.REQUIRE_2FA_FOR_ROOT
        company_settings = getattr(self.company, "settings", None)
        return bool(company_settings and company_settings.require_2fa)

    # --- sessions ------------------------------------------------------------------------------
    def _get_session_auth_hash(self, secret=None):
        """Django logs a session out when this changes. Mixing in session_version lets
        "log out all devices" end every session without changing the password."""
        key_salt = "apps.accounts.models.User.get_session_auth_hash"
        return salted_hmac(
            key_salt, f"{self.password}:{self.session_version}", secret=secret, algorithm="sha256"
        ).hexdigest()


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class Invitation(TimeStampedModel):
    """Set-password link for a new user. Only the hash of the token is stored."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="invitations")
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    invited_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Invite for {self.user.email}"

    @property
    def is_usable(self) -> bool:
        return (
            self.accepted_at is None
            and self.expires_at > dj_timezone.now()
            and self.user.status == User.Status.INVITED
        )


class LoginLog(models.Model):
    class Event(models.TextChoices):
        LOGIN = "login", _("Logged in")
        FAILED = "failed", _("Wrong email or password")
        OTP_FAILED = "otp_failed", _("Wrong two-factor code")
        LOCKED = "locked", _("Locked out")
        BLOCKED = "blocked", _("Blocked (company or user status)")
        LOGOUT = "logout", _("Logged out")

    user = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL, related_name="login_logs"
    )
    email = models.CharField(max_length=254, blank=True)
    event = models.CharField(max_length=20, choices=Event.choices)
    reason = models.CharField(max_length=100, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.email} {self.event}"
