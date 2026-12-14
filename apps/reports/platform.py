"""Platform numbers for root: companies, usage and revenue (every company together).

Months are months in the platform's time zone (settings.TIME_ZONE).
Revenue is what root records on subscriptions (Billing has no payments of its own yet):
- monthly revenue now: every paid subscription running today, its price spread over its months
  (a 12-month subscription of 12,000 is 1,000 a month); a subscription without an end is monthly;
- booked per month: the price of the paid subscriptions that started in that month.
Trials are never revenue.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db.models import Count, F, IntegerField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone


def zone():
    return ZoneInfo(settings.TIME_ZONE)


def month_start(when: dt.datetime | None = None) -> dt.datetime:
    local = (when or timezone.now()).astimezone(zone())
    return local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def last_months(count: int = 12) -> list[dt.date]:
    """First days of the last `count` months, this month last."""
    first = month_start().date()
    months = []
    year, month = first.year, first.month
    for _ in range(count):
        months.append(dt.date(year, month, 1))
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(months))


def _count(model, *, field: str = "company", **filters):
    rows = (
        model.objects.filter(**{field: OuterRef("pk")}, **filters)
        .order_by()
        .values(field)
        .annotate(n=Count("pk"))
        .values("n")[:1]
    )
    return Coalesce(Subquery(rows, output_field=IntegerField()), Value(0))


def usage_queryset():
    """Companies with this month's usage: users, channels, contacts, messages."""
    from apps.accounts.models import User
    from apps.campaigns.models import CampaignRecipient
    from apps.channels.models import ChannelAccount
    from apps.companies.models import Company
    from apps.crm.models import Contact
    from apps.inbox.models import Message

    since = month_start()
    last_message = Subquery(
        Message.objects.filter(company=OuterRef("pk")).order_by("-created_at").values("created_at")[:1]
    )
    return (
        Company.objects.select_related("plan")
        .annotate(
            users_n=_count(User, status__in=(User.Status.ACTIVE, User.Status.INVITED)),
            channels_n=_count(ChannelAccount),
            contacts_n=_count(Contact, deleted_at__isnull=True),
            conversation_messages_n=_count(Message, created_at__gte=since, kind__in=_counted_kinds()),
            campaign_messages_n=_count(CampaignRecipient, sent_at__gte=since),
            last_message_at=last_message,
        )
        .annotate(messages_n=F("conversation_messages_n") + F("campaign_messages_n"))
    )


def _counted_kinds():
    from apps.inbox.models import Message

    return [k for k in Message.Kind.values if k != Message.Kind.NOTE]


def company_usage(company) -> dict:
    """This month's usage of one company (the same numbers as the root usage table)."""
    row = usage_queryset().get(pk=company.pk)
    return {
        "users": row.users_n,
        "channels": row.channels_n,
        "contacts": row.contacts_n,
        "messages": row.messages_n,
        "last_message_at": row.last_message_at,
    }


def months_of(subscription) -> int:
    if subscription.ends_at is None:
        return 1
    days = (subscription.ends_at - subscription.starts_at).days
    return max(1, round(days / 30.44))


def running_paid_subscriptions():
    from apps.companies.models import Company, Subscription

    now = timezone.now()
    return (
        Subscription.objects.filter(status=Subscription.Status.ACTIVE, starts_at__lte=now)
        .filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now))
        .exclude(company__status=Company.Status.CLOSED)
        .select_related("plan")
    )


def monthly_revenue() -> tuple[Decimal, dict]:
    """(monthly revenue now, {plan name: monthly revenue})."""
    total = Decimal("0")
    by_plan: dict = defaultdict(lambda: Decimal("0"))
    for sub in running_paid_subscriptions():
        monthly = (sub.price or Decimal("0")) / months_of(sub)
        total += monthly
        by_plan[sub.plan.name] += monthly
    return total.quantize(Decimal("0.01")), {k: v.quantize(Decimal("0.01")) for k, v in by_plan.items()}


def booked_per_month(months: list[dt.date]) -> list[Decimal]:
    from apps.companies.models import Subscription

    first = dt.datetime.combine(months[0], dt.time.min, tzinfo=zone())
    rows = (
        Subscription.objects.exclude(status=Subscription.Status.TRIAL)
        .filter(starts_at__gte=first)
        .annotate(month=TruncMonth("starts_at", tzinfo=zone()))
        .order_by()
        .values("month")
        .annotate(total=Sum("price"))
    )
    found = {
        row["month"].date() if isinstance(row["month"], dt.datetime) else row["month"]: row["total"]
        for row in rows
    }
    return [found.get(month) or Decimal("0") for month in months]


def companies_per_month(months: list[dt.date]) -> list[int]:
    from apps.companies.models import Company

    first = dt.datetime.combine(months[0], dt.time.min, tzinfo=zone())
    rows = (
        Company.objects.filter(created_at__gte=first)
        .annotate(month=TruncMonth("created_at", tzinfo=zone()))
        .order_by()
        .values("month")
        .annotate(n=Count("pk"))
    )
    found = {
        row["month"].date() if isinstance(row["month"], dt.datetime) else row["month"]: row["n"]
        for row in rows
    }
    return [found.get(month, 0) for month in months]


def messages_this_month() -> int:
    from apps.campaigns.models import CampaignRecipient
    from apps.inbox.models import Message

    since = month_start()
    return (
        Message.objects.filter(created_at__gte=since, kind__in=_counted_kinds()).count()
        + CampaignRecipient.objects.filter(sent_at__gte=since).count()
    )
