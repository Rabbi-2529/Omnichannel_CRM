"""Company business logic. Root panel pages, seed_demo, scheduled jobs and tests all use these functions.

Every change is written to the audit log and pushed live: "root.companies.changed" to every root user
(lists and dashboards refresh) and "company.changed" to the company's own users.
"""

import datetime as dt
import zoneinfo
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext as _

from apps.core import audit, platform
from apps.core.emails import queue_email
from apps.core.realtime import push_to_company, push_to_root

from .models import Company, CompanySettings, Plan, Subscription

DEFAULT_TRIAL_DAYS = 14  # used when the root panel setting is missing


def notify_changed(company: Company, what: str) -> None:
    """Tell open pages a company changed: root lists and dashboards, and the company's own users."""
    push_to_root("root.companies.changed", {"id": str(company.public_id), "what": what})
    push_to_company(company.pk, "company.changed", {"what": what})


def end_of_day(day: dt.date, tz_name: str) -> dt.datetime:
    """23:59:59 of `day` in the company's timezone (subscriptions end at the end of the chosen day)."""
    try:
        zone = zoneinfo.ZoneInfo(tz_name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        zone = zoneinfo.ZoneInfo("Asia/Dhaka")
    return dt.datetime.combine(day, dt.time(23, 59, 59), tzinfo=zone)


@dataclass
class OwnerData:
    full_name: str
    email: str
    mobile: str = ""
    password: str | None = None  # None = send an invite link (the default)


def unique_slug(name: str, wanted: str | None = None) -> str:
    base = slugify(wanted or name)[:50] or "company"
    slug, number = base, 2
    while Company.objects.filter(slug=slug).exists():
        slug = f"{base}-{number}"
        number += 1
    return slug


def create_company(
    *,
    name: str,
    email: str,
    phone: str,
    plan: Plan,
    owner: OwnerData,
    created_by=None,
    request=None,
    slug: str | None = None,
    status: str = Company.Status.TRIAL,
    trial_days: int | None = None,
    starts_at=None,
    ends_at=None,
    business_type: str = "",
    address: str = "",
    country: str = "BD",
    timezone_name: str = "Asia/Dhaka",
    language: str = "en",
    root_notes: str = "",
    limit_overrides: dict | None = None,
    send_welcome: bool = True,
) -> Company:
    """Create a company with everything it needs, in one transaction (all or nothing):
    company, settings, subscription, default roles, default team and the Owner user.
    The welcome or invite email goes out after the transaction commits."""
    from apps.accounts.models import User
    from apps.accounts.services import create_invitation
    from apps.rbac.models import Team
    from apps.rbac.services import create_default_company_roles

    email_normalized = User.objects.normalize_email(owner.email)
    if User.objects.filter(email__iexact=email_normalized).exists():
        raise ValidationError({"owner_email": _("A user with this email already exists.")})
    if slug and Company.objects.filter(slug=slug).exists():
        raise ValidationError({"slug": _("This short name is already used.")})
    if not plan.is_active:
        raise ValidationError({"plan": _("This plan is not active.")})
    if status not in (Company.Status.TRIAL, Company.Status.ACTIVE):
        raise ValidationError({"status": _("A new company must start as Trial or Active.")})

    if trial_days is None:
        trial_days = platform.value("default_trial_days") or DEFAULT_TRIAL_DAYS
    now = timezone.now()
    with transaction.atomic():
        company = Company.objects.create(
            name=name,
            slug=slug or unique_slug(name),
            email=email,
            phone=phone,
            plan=plan,
            status=status,
            business_type=business_type,
            address=address,
            country=country,
            timezone=timezone_name,
            language=language,
            root_notes=root_notes,
            limit_overrides=limit_overrides or {},
            created_by=created_by,
        )
        CompanySettings.objects.create(company=company)

        if status == Company.Status.TRIAL:
            trial_end = now + timedelta(days=trial_days)
            Subscription.objects.create(
                company=company,
                plan=plan,
                status=Subscription.Status.TRIAL,
                trial_ends_at=ends_at or trial_end,
                starts_at=starts_at or now,
                ends_at=ends_at or trial_end,
                created_by=created_by,
            )
        else:
            Subscription.objects.create(
                company=company,
                plan=plan,
                status=Subscription.Status.ACTIVE,
                starts_at=starts_at or now,
                ends_at=ends_at,
                price=plan.price_monthly,
                created_by=created_by,
            )

        roles = create_default_company_roles(company)
        owner_user = User.objects.create_company_user(
            company=company,
            email=email_normalized,
            full_name=owner.full_name,
            mobile=owner.mobile,
            role=roles["owner"],
            is_owner=True,
            password=owner.password,
            status=User.Status.ACTIVE if owner.password else User.Status.INVITED,
            must_change_password=bool(owner.password),
            created_by=created_by,
        )
        Team.objects.create(company=company, name="Support")
        # Phase 7 adds: default sales pipeline and stages, ticket categories, SLA policy.

        audit.log(
            "company.created",
            request=request,
            actor=created_by,
            obj=company,
            changes={"plan": plan.code, "status": status, "owner": owner_user.email},
        )

        if send_welcome:
            if owner.password:
                queue_email(
                    owner_user.email,
                    "welcome",
                    {
                        "full_name": owner_user.full_name,
                        "company_name": company.name,
                        "login_url": _absolute(reverse("accounts:login")),
                    },
                    language=company.language,
                )
            else:
                _invitation, token = create_invitation(owner_user, invited_by=created_by)
                queue_email(
                    owner_user.email,
                    "invite",
                    {
                        "full_name": owner_user.full_name,
                        "company_name": company.name,
                        "invite_url": _absolute(reverse("accounts:invite_accept", args=[token])),
                        "hours": _invite_hours(),
                    },
                    language=company.language,
                )
        notify_changed(company, "created")
    return company


def _absolute(path: str) -> str:
    from django.conf import settings

    return f"{settings.SITE_URL}{path}"


def _invite_hours() -> int:
    from django.conf import settings

    return settings.INVITE_EXPIRY_HOURS


def set_company_status(company: Company, status: str, *, by=None, request=None, reason: str = "") -> Company:
    """Suspend, activate, expire or close a company. Open sessions and sockets of its users
    are checked at once: blocked users are logged out in real time."""
    from apps.core.realtime import company_group, request_session_check

    old = company.status
    company.status = status
    company.suspended_reason = reason if status == Company.Status.SUSPENDED else ""
    company.closed_at = timezone.now() if status == Company.Status.CLOSED else None
    company.save(update_fields=["status", "suspended_reason", "closed_at", "updated_at"])
    audit.log(
        f"company.status.{status}",
        request=request,
        actor=by,
        obj=company,
        changes={"status": [old, status], "reason": reason},
    )
    request_session_check(company_group(company.pk))
    notify_changed(company, "status")
    return company


# --- Root panel actions ---------------------------------------------------------------------------
def update_company(company: Company, changed: list[str], before: dict, *, by=None, request=None) -> None:
    """After the edit form saved `company`: audit what changed and refresh open pages."""
    if not changed:
        return
    after = {name: getattr(company, name) for name in changed}
    audit.log(
        "company.updated",
        request=request,
        actor=by,
        obj=company,
        changes={name: [_plain(before.get(name)), _plain(after[name])] for name in changed},
    )
    notify_changed(company, "details")


def change_plan(company: Company, plan: Plan, limit_overrides: dict, *, by=None, request=None) -> Company:
    """Move a company to another plan and set its own limits (empty = the plan's limits)."""
    if not plan.is_active and plan.pk != company.plan_id:
        raise ValidationError({"plan": _("This plan is not active.")})
    old_plan, old_overrides = company.plan, dict(company.limit_overrides)
    overrides = {k: int(v) for k, v in limit_overrides.items() if k in Plan.LIMIT_FIELDS and v is not None}
    if "features" in old_overrides:
        overrides["features"] = old_overrides["features"]
    with transaction.atomic():
        company.plan = plan
        company.limit_overrides = overrides
        company.save(update_fields=["plan", "limit_overrides", "updated_at"])
        current = company.subscriptions.first()
        if current is not None and current.plan_id != plan.pk:
            current.plan = plan
            current.save(update_fields=["plan", "updated_at"])
        audit.log(
            "company.plan_changed",
            request=request,
            actor=by,
            obj=company,
            changes={
                "plan": [old_plan.code, plan.code],
                "limits": [_without_features(old_overrides), _without_features(overrides)],
            },
        )
        notify_changed(company, "plan")
    return company


def set_subscription(
    company: Company,
    *,
    kind: str,
    ends_at: dt.datetime | None,
    price: Decimal | None = None,
    note: str = "",
    by=None,
    request=None,
) -> Subscription:
    """Extend a trial, or start / extend a paid subscription (e.g. after a manual payment).

    kind "trial": the current trial gets the new end date (or a new trial starts).
    kind "paid":  the current paid period gets the new end date and price, or a paid period starts
                  now (a running trial ends today). ends_at None = no end date.
    An expired company becomes usable again at once.
    """
    now = timezone.now()
    if kind not in ("trial", "paid"):
        raise ValidationError({"kind": _("Choose trial or paid.")})
    if kind == "trial" and ends_at is None:
        raise ValidationError({"ends_at": _("A trial needs an end date.")})
    if ends_at is not None and ends_at <= now:
        raise ValidationError({"ends_at": _("The end date must be in the future.")})

    S = Subscription.Status
    with transaction.atomic():
        current = company.subscriptions.select_for_update().first()
        if kind == "trial":
            if current is not None and current.status == S.TRIAL:
                sub = current
                sub.ends_at = sub.trial_ends_at = ends_at
                sub.note = note or sub.note
                sub.save(update_fields=["ends_at", "trial_ends_at", "note", "updated_at"])
            else:
                sub = Subscription.objects.create(
                    company=company,
                    plan=company.plan,
                    status=S.TRIAL,
                    trial_ends_at=ends_at,
                    starts_at=now,
                    ends_at=ends_at,
                    note=note,
                    created_by=by,
                )
            new_status = Company.Status.TRIAL
        else:
            running = current is not None and current.status in (S.ACTIVE, S.PAST_DUE)
            if running and current.plan_id == company.plan_id:
                sub = current
                sub.status = S.ACTIVE
                sub.ends_at = ends_at
                if price is not None:
                    sub.price = price
                sub.note = note or sub.note
                sub.save(update_fields=["status", "ends_at", "price", "note", "updated_at"])
            else:
                if current is not None and current.status == S.TRIAL and (current.ends_at or now) > now:
                    current.ends_at = current.trial_ends_at = now  # the trial ends when paid use starts
                    current.save(update_fields=["ends_at", "trial_ends_at", "updated_at"])
                sub = Subscription.objects.create(
                    company=company,
                    plan=company.plan,
                    status=S.ACTIVE,
                    starts_at=now,
                    ends_at=ends_at,
                    price=company.plan.price_monthly if price is None else price,
                    note=note,
                    created_by=by,
                )
            new_status = Company.Status.ACTIVE

        old_status = company.status
        usable = (Company.Status.TRIAL, Company.Status.ACTIVE, Company.Status.EXPIRED)
        if old_status in usable and old_status != new_status:  # suspended / closed stay as they are
            company.status = new_status
            company.save(update_fields=["status", "updated_at"])
        audit.log(
            "company.subscription_changed",
            request=request,
            actor=by,
            obj=company,
            changes={
                "kind": kind,
                "ends_at": ends_at.isoformat() if ends_at else None,
                "price": str(sub.price),
                "status": [old_status, company.status],
                "note": note,
            },
        )
        notify_changed(company, "subscription")
    return sub


def usable_status(company: Company) -> str:
    """The status a company gets back after a suspension or closure: from its subscription."""
    sub = company.subscriptions.first()
    if sub is not None and sub.ends_at is not None and sub.expires_at() <= timezone.now():
        return Company.Status.EXPIRED
    if sub is not None and sub.status == Subscription.Status.TRIAL:
        return Company.Status.TRIAL
    return Company.Status.ACTIVE


def reactivate_company(company: Company, *, by=None, request=None) -> Company:
    """Activate a suspended company or restore a closed one."""
    if company.status not in (Company.Status.SUSPENDED, Company.Status.CLOSED):
        raise ValidationError(_("Only a suspended or closed company can be activated."))
    return set_company_status(company, usable_status(company), by=by, request=request)


def expire_due_subscriptions(now=None) -> list[Company]:
    """Scheduled job (hourly): companies whose subscription ended more than its grace days ago
    become Expired. Their users are logged out at once (owners keep a renewal page)."""
    now = now or timezone.now()
    expired = []
    candidates = (
        Subscription.objects.filter(
            ends_at__isnull=False, ends_at__lte=now, company__status__in=Company.LOGIN_STATUSES
        )
        .select_related("company")
        .order_by("company_id", "-starts_at", "-id")
    )
    seen = set()
    for sub in candidates:
        if sub.company_id in seen:
            continue
        seen.add(sub.company_id)
        company = sub.company
        if company.subscriptions.first().pk != sub.pk or sub.expires_at() > now:
            continue  # a newer period exists, or still in the grace days
        sub.status = Subscription.Status.EXPIRED
        sub.save(update_fields=["status", "updated_at"])
        set_company_status(company, Company.Status.EXPIRED, reason="subscription ended")
        from apps.billing.notices import send_expired

        send_expired(company)
        expired.append(company)
    return expired


def purge_closed_companies(now=None) -> list[str]:
    """Scheduled job (daily): delete companies closed longer than the retention days set in the
    root panel (default 30), with all their data. The audit log keeps a line for each one."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=platform.value("closed_retention_days"))
    removed = []
    for company in Company.objects.filter(status=Company.Status.CLOSED, closed_at__lte=cutoff):
        with transaction.atomic():
            audit.log(
                "company.purged",
                changes={
                    "name": company.name,
                    "slug": company.slug,
                    "public_id": str(company.public_id),
                    "closed_at": company.closed_at.isoformat(),
                },
            )
            name = company.name
            company_pk = company.pk
            public_files = [company.logo.name] if company.logo else []
            public_files += list(company.users.exclude(avatar="").values_list("avatar", flat=True))
            company.delete()
            # Files are not rows: remove them too once the rows are really gone.
            transaction.on_commit(lambda pk=company_pk, files=public_files: remove_company_files(pk, files))
        push_to_root("root.companies.changed", {"what": "purged"})
        removed.append(name)
    return removed


PRIVATE_COMPANY_FOLDERS = ("inbox", "imports", "exports")  # each keeps files under <folder>/<company pk>/


def remove_company_files(company_pk: int, public_files: list[str]) -> None:
    """Deletes a purged company's attachments, imports and data exports, its logo and avatars."""
    from django.core.files.storage import default_storage, storages

    private = storages["private"]
    for folder in PRIVATE_COMPANY_FOLDERS:
        _delete_tree(private, f"{folder}/{company_pk}")
    for name in public_files:
        default_storage.delete(name)


def _delete_tree(storage, folder: str) -> None:
    """Every file under `folder` (works with any storage), then the empty folders on disk."""
    import contextlib
    import shutil

    try:
        folders, files = storage.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return
    for name in files:
        storage.delete(f"{folder}/{name}")
    for name in folders:
        _delete_tree(storage, f"{folder}/{name}")
    with contextlib.suppress(NotImplementedError):  # storages without folders on disk
        shutil.rmtree(storage.path(folder), ignore_errors=True)


def _plain(value):
    if value is None or isinstance(value, (str, int, float, bool, list, dict)):
        return value
    return str(value)


def _without_features(overrides: dict) -> dict:
    return {k: v for k, v in overrides.items() if k != "features"}
