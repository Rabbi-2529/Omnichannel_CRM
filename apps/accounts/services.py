"""Login rules, invitations, sessions and availability."""

import secrets
from datetime import timedelta
from typing import NamedTuple

from django.conf import settings
from django.contrib.auth import update_session_auth_hash
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core import audit
from apps.core.realtime import push_to_company, push_to_user, request_session_check, user_group

from .models import Invitation, User, hash_token


class AccessProblem(NamedTuple):
    code: str
    message: str


def company_access_problem(user) -> AccessProblem | None:
    """Why this user may not use the company panel now, or None if they may."""
    if user.is_root_user:
        return None
    from apps.companies.models import Company

    company = user.company
    if company is None:
        return AccessProblem("no_company", _("Your account is not linked to a company."))
    if company.status == Company.Status.SUSPENDED:
        return AccessProblem("suspended", _("Your company account is suspended. Please contact support."))
    if company.status == Company.Status.CLOSED:
        return AccessProblem("closed", _("This company account is closed."))
    if company.status == Company.Status.EXPIRED and not user.can("settings.billing"):
        return AccessProblem(
            "expired",
            _("Your company's subscription has expired. Please ask your company owner to renew it."),
        )
    return None


def landing_url(user) -> str:
    """Where a user goes after login."""
    if user.is_root_user:
        return reverse("root:dashboard")
    return reverse("app:dashboard")


# --- Invitations ----------------------------------------------------------------------------------
def create_invitation(user, invited_by=None) -> tuple[Invitation, str]:
    """A new set-password link for an invited user. Returns (invitation, raw token).
    Older unused links of the same user stop working."""
    raw = secrets.token_urlsafe(32)
    with transaction.atomic():
        Invitation.objects.filter(user=user, accepted_at__isnull=True).update(expires_at=timezone.now())
        invitation = Invitation.objects.create(
            user=user,
            token_hash=hash_token(raw),
            expires_at=timezone.now() + timedelta(hours=settings.INVITE_EXPIRY_HOURS),
            invited_by=invited_by,
        )
    return invitation, raw


def get_usable_invitation(raw_token: str) -> Invitation | None:
    invitation = (
        Invitation.objects.select_related("user", "user__company")
        .filter(token_hash=hash_token(raw_token))
        .first()
    )
    if invitation is None or not invitation.is_usable:
        return None
    return invitation


@transaction.atomic
def accept_invitation(invitation: Invitation, password: str, request=None) -> User:
    user = invitation.user
    user.set_password(password)
    user.status = User.Status.ACTIVE
    user.must_change_password = False
    user.save(update_fields=["password", "status", "must_change_password", "updated_at"])
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=["accepted_at", "updated_at"])
    audit.log("user.invite_accepted", request=request, actor=user, obj=user)
    return user


# --- Sessions -------------------------------------------------------------------------------------
def log_out_other_devices(request, user) -> None:
    """End every other session of this user (other browsers and phones). This browser stays logged in."""
    user.session_version += 1
    user.save(update_fields=["session_version", "updated_at"])
    update_session_auth_hash(request, user)
    audit.log("user.logout_other_devices", request=request, obj=user)
    request_session_check(user_group(user.pk))


def deactivate_user(user, *, by=None, request=None) -> User:
    """Block a user at once: their pages and open sockets are logged out in real time.
    (Reassigning their open conversations is added with the inbox in phase 5.)"""
    user.status = User.Status.INACTIVE
    user.save(update_fields=["status", "updated_at"])
    audit.log("user.deactivated", request=request, actor=by, obj=user)
    request_session_check(user_group(user.pk))
    return user


# --- Availability ---------------------------------------------------------------------------------
def set_availability(user, value: str) -> None:
    if value not in User.Availability.values:
        raise ValueError(f"Unknown availability {value}")
    user.availability = value
    user.save(update_fields=["availability", "updated_at"])
    if user.company_id:
        push_to_company(user.company_id, "presence.availability", {"user_id": user.pk, "availability": value})
        from django.db import transaction

        from apps.channels import widget

        company_id = user.company_id
        transaction.on_commit(lambda: widget.push_online(company_id))  # website chat: online / away


def set_appearance(user, appearance: dict, *, origin: str = "") -> None:
    """Save the user's own look (already cleaned by apps.core.theme.clean) and send it to the
    user's other open tabs, which change at once. `origin` lets the sending tab ignore its echo."""
    user.appearance = appearance
    user.save(update_fields=["appearance", "updated_at"])
    push_to_user(user.pk, "ui.theme", {"appearance": appearance, "origin": origin})


# --- Root actions on users ------------------------------------------------------------------------
def _absolute(path: str) -> str:
    return f"{settings.SITE_URL}{path}"


def _invite_context(user, raw_token: str) -> dict:
    from apps.core.platform import brand_name

    place = str(_("the root panel")) if user.is_root_user else user.company.name
    return {
        "full_name": user.full_name,
        "company_name": place,
        "invite_url": _absolute(reverse("accounts:invite_accept", args=[raw_token])),
        "hours": settings.INVITE_EXPIRY_HOURS,
        "brand_name": brand_name(),
    }


def _email_language(user) -> str | None:
    if user.language:
        return user.language
    return user.company.language if user.company_id else None


def send_invite(user, *, by=None, request=None) -> None:
    """(Re)send a set-password link to a user who has not accepted their invitation yet.
    Older links stop working."""
    from apps.core.emails import queue_email

    if user.status != User.Status.INVITED:
        raise ValueError("Only invited users get an invite link")
    _invitation, raw = create_invitation(user, invited_by=by)
    queue_email(user.email, "invite", _invite_context(user, raw), language=_email_language(user))
    audit.log("user.invite_sent", request=request, actor=by, obj=user, company=user.company_id)


def send_password_reset_link(user, *, by=None, request=None) -> None:
    """Email an active user a link to choose a new password (root never sees or sets it)."""
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    from apps.core.emails import queue_email

    if user.status != User.Status.ACTIVE:
        raise ValueError("Only active users get a reset link")
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    path = reverse("accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token})
    queue_email(
        user.email,
        "password_reset",
        {
            "full_name": user.full_name,
            "reset_url": _absolute(path),
            "hours": settings.PASSWORD_RESET_TIMEOUT // 3600,
        },
        language=_email_language(user),
    )
    audit.log("user.password_reset_sent", request=request, actor=by, obj=user, company=user.company_id)


def invite_root_user(*, full_name: str, email: str, mobile: str = "", role, by=None, request=None) -> User:
    """Add a root staff member. They get an invite link, choose a password and set up two-factor login."""
    from django.core.exceptions import ValidationError

    if role is None or role.company_id is not None:
        raise ValidationError({"role": _("Choose a root role.")})
    email = User.objects.normalize_email(email)
    if User.objects.filter(email__iexact=email).exists():
        raise ValidationError({"email": _("A user with this email already exists.")})
    with transaction.atomic():
        user = User.objects.create_root_user(
            email, full_name, role=role, mobile=mobile, status=User.Status.INVITED, created_by=by
        )
        audit.log("root_user.created", request=request, actor=by, obj=user, changes={"role": role.name})
        send_invite(user, by=by, request=request)
        push_to_root_staff_changed()
    return user


def _active_super_admins():
    return User.objects.filter(level=User.Level.ROOT, status=User.Status.ACTIVE, role__key="super_admin")


def change_root_role(user, role, *, by=None, request=None) -> User:
    from django.core.exceptions import ValidationError

    if not user.is_root_user or role is None or role.company_id is not None:
        raise ValidationError({"role": _("Choose a root role.")})
    if user.role_id == role.pk:
        return user
    losing_super = user.role is not None and user.role.key == "super_admin" and role.key != "super_admin"
    if losing_super and not _active_super_admins().exclude(pk=user.pk).exists():
        raise ValidationError({"role": _("There must always be at least one active Super Admin.")})
    old = user.role.name if user.role else ""
    user.role = role
    user.save(update_fields=["role", "updated_at"])
    audit.log(
        "root_user.role_changed", request=request, actor=by, obj=user, changes={"role": [old, role.name]}
    )
    request_session_check(user_group(user.pk))  # open pages re-read their permissions on next load
    push_to_root_staff_changed()
    return user


def set_root_user_active(user, active: bool, *, by=None, request=None) -> User:
    """Deactivate (logged out at once, everywhere) or activate a root staff member."""
    from django.core.exceptions import ValidationError

    if not user.is_root_user:
        raise ValidationError(_("This is not a root user."))
    if not active:
        if by is not None and by.pk == user.pk:
            raise ValidationError(_("You cannot deactivate yourself."))
        is_super = user.role is not None and user.role.key == "super_admin"
        if is_super and not _active_super_admins().exclude(pk=user.pk).exists():
            raise ValidationError(_("There must always be at least one active Super Admin."))
        deactivate_user(user, by=by, request=request)
    else:
        if user.status != User.Status.INACTIVE:
            return user
        user.status = User.Status.ACTIVE if user.has_usable_password() else User.Status.INVITED
        user.save(update_fields=["status", "updated_at"])
        audit.log("user.activated", request=request, actor=by, obj=user)
    push_to_root_staff_changed()
    return user


def push_to_root_staff_changed() -> None:
    from apps.core.realtime import push_to_root

    push_to_root("root.staff.changed", {})
