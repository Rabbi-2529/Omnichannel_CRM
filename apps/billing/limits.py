"""Plan limits in one place (Phase 10).

Users, channels and contacts are counted where they are added (apps.company_admin, apps.channels,
apps.crm). This module adds the two that grow by themselves and the shared wording:

- **Messages a month**: every message the company sends (agent replies, bot and automatic replies,
  campaign messages, on every channel) takes one from this month's allowance in the company's time
  zone. Messages from customers are free and are never refused. A message the provider refuses at
  once is given back; one it reports as failed later still counts.
- **Storage**: the files sent and received in conversations. Agents cannot attach more once it is
  full; files from customers are always kept.

    from apps.billing import limits
    limits.reserve_messages(company)            # raises LimitReached when the month is used up
    limits.reserve_messages(company, 500, partial=True)   # -> how many could be taken
    limits.check_storage(company, upload.size)
"""

from __future__ import annotations

import datetime as dt
import zoneinfo
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Sum
from django.utils import formats, timezone
from django.utils.translation import gettext as _

from .models import UsageCounter

MB = 1024 * 1024
WARN_AT = 80  # % of a limit: the meter turns orange, the billing banner shows from 90 %


class LimitReached(ValidationError):
    """A plan limit stops this. The text says what is full and how to get more."""


def upgrade_hint() -> str:
    return _("Upgrade your plan in Settings → Billing to get more.")


def with_hint(text: str) -> str:
    return f"{text} {upgrade_hint()}"


# --- Months in the company's time zone ------------------------------------------------------------
def zone(company) -> zoneinfo.ZoneInfo:
    try:
        return zoneinfo.ZoneInfo(company.timezone or "Asia/Dhaka")
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return zoneinfo.ZoneInfo("Asia/Dhaka")


def month_of(company, at: dt.datetime | None = None) -> dt.date:
    """The first day of the month `at` falls in, in the company's time zone."""
    local = (at or timezone.now()).astimezone(zone(company))
    return local.date().replace(day=1)


def month_bounds(company, month: dt.date) -> tuple[dt.datetime, dt.datetime]:
    tz = zone(company)
    start = dt.datetime.combine(month, dt.time.min, tzinfo=tz)
    following = (month.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    return start, dt.datetime.combine(following, dt.time.min, tzinfo=tz)


def next_month_start(company) -> dt.date:
    month = month_of(company)
    return (month.replace(day=28) + dt.timedelta(days=4)).replace(day=1)


# --- Messages a month -----------------------------------------------------------------------------
def counted_messages(company, month: dt.date) -> int:
    """Messages sent in a month, counted from the tables. Used once, when the month's counter is made
    (so the first month after this update starts right), and by the tests."""
    from apps.campaigns.models import CampaignRecipient
    from apps.inbox.models import Message

    start, end = month_bounds(company, month)
    sent = (
        Message.objects.filter(
            company=company,
            direction=Message.Direction.OUT,
            sender_type__in=(Message.Sender.USER, Message.Sender.BOT, Message.Sender.API),
            created_at__gte=start,
            created_at__lt=end,
        )
        .exclude(kind=Message.Kind.NOTE)
        .exclude(status=Message.Status.FAILED, sent_at__isnull=True)
        .count()
    )
    campaigns = CampaignRecipient.objects.filter(
        campaign__company=company, sent_at__gte=start, sent_at__lt=end
    ).count()
    return sent + campaigns


def _counter(company, month: dt.date) -> UsageCounter:
    metric = UsageCounter.Metric.MESSAGES_OUT
    row = UsageCounter.objects.filter(company=company, month=month, metric=metric).first()
    if row is not None:
        return row
    try:
        with transaction.atomic():
            return UsageCounter.objects.create(
                company=company, month=month, metric=metric, value=counted_messages(company, month)
            )
    except IntegrityError:  # made by another request at the same moment
        return UsageCounter.objects.get(company=company, month=month, metric=metric)


def messages_used(company, at: dt.datetime | None = None) -> int:
    return _counter(company, month_of(company, at)).value


def messages_left(company) -> int:
    return max(0, company.limit("monthly_messages") - messages_used(company))


def messages_full_text(company) -> str:
    starts = formats.date_format(next_month_start(company), "j F Y")
    return with_hint(
        _("Your plan's %(limit)s messages for this month are used up. They start again on %(date)s.")
        % {"limit": f"{company.limit('monthly_messages'):,}", "date": starts}
    )


def reserve_messages(company, count: int = 1, *, partial: bool = False) -> int:
    """Take `count` messages from this month's allowance, in one atomic UPDATE.

    Returns how many were taken. Without `partial` it is all or nothing: LimitReached when fewer
    are left. With `partial` it takes what is left (maybe 0) — campaigns send that many and pause."""
    if count <= 0:
        return 0
    limit = company.limit("monthly_messages")
    row = _counter(company, month_of(company))
    now = timezone.now()
    taken = UsageCounter.objects.filter(pk=row.pk, value__lte=limit - count).update(
        value=F("value") + count, updated_at=now
    )
    if taken:
        return count
    if not partial:
        raise LimitReached(messages_full_text(company))
    for _attempt in range(5):  # someone else may take some at the same moment: try again
        current = UsageCounter.objects.filter(pk=row.pk).values_list("value", flat=True).first() or 0
        left = limit - current
        if left <= 0:
            return 0
        take = min(left, count)
        if UsageCounter.objects.filter(pk=row.pk, value=current).update(value=current + take, updated_at=now):
            return take
    return 0


def release_messages(company, count: int = 1, at: dt.datetime | None = None) -> None:
    """Give messages back to the month they were taken in (the provider refused them at once)."""
    if count <= 0:
        return
    UsageCounter.objects.filter(
        company=company,
        month=month_of(company, at),
        metric=UsageCounter.Metric.MESSAGES_OUT,
        value__gte=count,
    ).update(value=F("value") - count, updated_at=timezone.now())


# --- Storage --------------------------------------------------------------------------------------
def storage_used(company) -> int:
    """Bytes of the files in the company's conversations."""
    from apps.inbox.models import Attachment

    return Attachment.objects.filter(company=company).aggregate(total=Sum("size"))["total"] or 0


def check_storage(company, adding: int) -> None:
    limit_mb = company.limit("storage_mb")
    if storage_used(company) + max(0, adding) > limit_mb * MB:
        raise LimitReached(
            with_hint(
                _("Your plan's %(limit)s of file storage is full, so no more files can be attached.")
                % {"limit": human_size(limit_mb * MB)}
            )
        )


def human_size(size: int) -> str:
    if size >= 1024 * MB:
        return f"{size / (1024 * MB):.1f} GB".replace(".0 GB", " GB")
    if size >= MB:
        return f"{size / MB:.1f} MB".replace(".0 MB", " MB")
    return f"{max(size, 0) // 1024} KB"


# --- Meters for the billing page and the root panel ------------------------------------------------
@dataclass
class Meter:
    key: str
    label: str
    used: int
    limit: int
    is_bytes: bool = False
    note: str = ""

    @property
    def percent(self) -> int:
        if self.limit <= 0:
            return 100 if self.used > 0 else 0
        return min(100, round(self.used * 100 / self.limit))

    @property
    def state(self) -> str:
        if self.limit <= 0 or self.used >= self.limit:
            return "full"
        return "warn" if self.percent >= WARN_AT else "ok"

    @property
    def used_text(self) -> str:
        return human_size(self.used) if self.is_bytes else f"{self.used:,}"

    @property
    def limit_text(self) -> str:
        return human_size(self.limit) if self.is_bytes else f"{self.limit:,}"


def meters(company) -> list[Meter]:
    from apps.channels.services import live_channels
    from apps.companies.models import LIMIT_LABELS
    from apps.company_admin.services import seats_used
    from apps.crm.services import contacts_used

    return [
        Meter("max_users", str(LIMIT_LABELS["max_users"]), seats_used(company), company.limit("max_users")),
        Meter(
            "max_channels",
            str(LIMIT_LABELS["max_channels"]),
            live_channels(company).count(),
            company.limit("max_channels"),
        ),
        Meter(
            "max_contacts",
            str(LIMIT_LABELS["max_contacts"]),
            contacts_used(company),
            company.limit("max_contacts"),
        ),
        Meter(
            "monthly_messages",
            _("Messages sent this month"),
            messages_used(company),
            company.limit("monthly_messages"),
            note=_("Starts again on %(date)s")
            % {"date": formats.date_format(next_month_start(company), "j M")},
        ),
        Meter(
            "storage_mb",
            _("File storage"),
            storage_used(company),
            company.limit("storage_mb") * MB,
            is_bytes=True,
        ),
    ]


def limit_after_change(company, plan, name: str) -> int:
    """The limit a company would have on another plan (its own limits set by root stay)."""
    override = company.limit_overrides.get(name)
    return int(override) if override is not None else getattr(plan, name)


def has_feature_on(company, plan, feature: str) -> bool:
    overrides = company.limit_overrides.get("features", {})
    if feature in overrides:
        return bool(overrides[feature])
    return bool((plan.features or {}).get(feature, False))


def change_warnings(company, plan) -> list[str]:
    """What would be over the limits on `plan`. Nothing is deleted on a smaller plan: these only
    stop adding more (and channels outside the plan stop sending)."""
    from apps.channels.services import FEATURE_FOR_TYPE, live_channels

    if plan.pk == company.plan_id:
        return []
    warnings = []
    for meter in meters(company):
        if meter.key == "monthly_messages":
            continue
        new_limit = limit_after_change(company, plan, meter.key)
        new_limit = new_limit * MB if meter.is_bytes else new_limit
        if meter.used > new_limit:
            used = human_size(meter.used) if meter.is_bytes else f"{meter.used:,}"
            allowed = human_size(new_limit) if meter.is_bytes else f"{new_limit:,}"
            warnings.append(
                _(
                    "%(what)s: you have %(used)s, %(plan)s allows %(allowed)s. Nothing is removed, but you "
                    "cannot add more until you are below the limit."
                )
                % {"what": meter.label, "used": used, "plan": plan.name, "allowed": allowed}
            )
    for channel in live_channels(company):
        feature = FEATURE_FOR_TYPE.get(channel.type)
        if feature and not has_feature_on(company, plan, feature):
            warnings.append(
                _(
                    "The channel “%(name)s” is not part of %(plan)s: it stops sending (messages from "
                    "customers still arrive)."
                )
                % {"name": channel.name, "plan": plan.name}
            )
    return warnings
