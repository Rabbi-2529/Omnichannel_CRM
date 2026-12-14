"""Report numbers.

Every number is counted from the real tables, per company, per day (in the company's time zone) and
per slice (channel x agent x team), into DailyStat by rollup():
- every hour: today and yesterday of every company (tasks.rollup_recent),
- every night: the last 35 days (late changes: a reopened conversation, a deal moved back),
- when a report needs a day nobody counted yet (or one counted before it ended).
Today is always counted when a report asks for it and never read from the table, so today's
numbers are exact to the second.

Which agent and team a number belongs to:
- new / resolved conversations, first replies, received messages: the conversation's agent and team
- replies sent: the agent who wrote them (the team of the conversation)
- tickets and SLA: the ticket's agent and team; the channel of its conversation
- satisfaction: the agent the survey was about; the channel and team of its conversation
- deals: their owner (no channel, no team)
- campaigns: the campaign's channel (no agent, no team)
A day is a day in the company's time zone. A number belongs to the day the thing happened:
a conversation to the day it started (new) and the day it was resolved (resolved), SLA results
to the day the ticket was resolved, a rating to the day it was given.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable, Iterator
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Q, QuerySet, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from .models import DailyStat, StatDay

METRICS = (
    "conversations_new",
    "conversations_resolved",
    "resolution_seconds",
    "first_responses",
    "first_response_seconds",
    "messages_in",
    "messages_out",
    "messages_auto",
    "tickets_new",
    "tickets_resolved",
    "ticket_resolution_seconds",
    "sla_tickets",
    "sla_breached",
    "sla_first_breached",
    "sla_resolve_breached",
    "csat_sent",
    "csat_answers",
    "csat_score_sum",
    "csat_good",
    "deals_new",
    "deals_won",
    "deals_won_value",
    "deals_lost",
    "campaign_sent",
    "campaign_delivered",
    "campaign_failed",
    "campaign_replied",
    "campaign_opted_out",
)
DIMENSIONS = ("channel_id", "agent_id", "team_id")
MAX_DAYS = 366
REFRESH_DAYS = 35  # the nightly rollup counts this many days again


# --- Days ------------------------------------------------------------------------------------------
def zone(company) -> dt.tzinfo:
    try:
        return ZoneInfo(company.timezone or settings.TIME_ZONE)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(settings.TIME_ZONE)


def local_today(company) -> dt.date:
    return timezone.now().astimezone(zone(company)).date()


def day_start(company, day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time.min, tzinfo=zone(company))


def days(start: dt.date, end: dt.date) -> list[dt.date]:
    return [start + dt.timedelta(days=n) for n in range((end - start).days + 1)]


# --- Counting from the real tables -----------------------------------------------------------------
def _took(field: str):
    return F(field) - F("created_at")


def _sources(company) -> Iterator[tuple[QuerySet, str, tuple, dict]]:
    """(rows, date field, (channel, agent, team) fields, numbers to add up)."""
    from apps.campaigns.models import CampaignRecipient
    from apps.inbox.models import Conversation, Message
    from apps.sales.models import Deal
    from apps.tickets.models import CsatSurvey, Ticket

    conversations = Conversation.objects.filter(company=company)
    conv = ("channel_account_id", "assigned_to_id", "team_id")
    yield conversations, "created_at", conv, {"conversations_new": Count("pk")}
    yield (
        conversations,
        "resolved_at",
        conv,
        {"conversations_resolved": Count("pk"), "resolution_seconds": Sum(_took("resolved_at"))},
    )
    yield (
        conversations,
        "first_response_at",
        conv,
        {"first_responses": Count("pk"), "first_response_seconds": Sum(_took("first_response_at"))},
    )

    messages = Message.objects.filter(company=company).exclude(kind=Message.Kind.NOTE)
    yield (
        messages.filter(direction=Message.Direction.IN),
        "created_at",
        ("channel_account_id", "conversation__assigned_to_id", "conversation__team_id"),
        {"messages_in": Count("pk")},
    )
    yield (
        messages.filter(direction=Message.Direction.OUT, sender_type=Message.Sender.USER),
        "created_at",
        ("channel_account_id", "sender_user_id", "conversation__team_id"),
        {"messages_out": Count("pk")},
    )
    yield (
        messages.filter(
            direction=Message.Direction.OUT,
            sender_type__in=(Message.Sender.BOT, Message.Sender.SYSTEM, Message.Sender.API),
        ),
        "created_at",
        ("channel_account_id", None, "conversation__team_id"),
        {"messages_auto": Count("pk")},
    )

    tickets = Ticket.objects.filter(company=company)
    tk = ("conversation__channel_account_id", "assigned_to_id", "team_id")
    sla = Q(sla_policy__isnull=False)
    yield tickets, "created_at", tk, {"tickets_new": Count("pk")}
    yield (
        tickets,
        "resolved_at",
        tk,
        {
            "tickets_resolved": Count("pk"),
            "ticket_resolution_seconds": Sum(_took("resolved_at")),
            "sla_tickets": Count("pk", filter=sla),
            "sla_breached": Count(
                "pk", filter=sla & (Q(first_response_breached=True) | Q(resolve_breached=True))
            ),
            "sla_first_breached": Count("pk", filter=sla & Q(first_response_breached=True)),
            "sla_resolve_breached": Count("pk", filter=sla & Q(resolve_breached=True)),
        },
    )

    surveys = CsatSurvey.objects.filter(company=company)
    cs = ("conversation__channel_account_id", "agent_id", "conversation__team_id")
    yield surveys, "created_at", cs, {"csat_sent": Count("pk")}
    yield (
        surveys.filter(rating__isnull=False),
        "answered_at",
        cs,
        {
            "csat_answers": Count("pk"),
            "csat_score_sum": Sum("rating"),
            "csat_good": Count("pk", filter=Q(rating__gte=4)),
        },
    )

    deals = Deal.objects.filter(company=company)
    owner = (None, "owner_id", None)
    yield deals, "created_at", owner, {"deals_new": Count("pk")}
    yield (
        deals.filter(status=Deal.Status.WON),
        "closed_at",
        owner,
        {"deals_won": Count("pk"), "deals_won_value": Sum("value")},
    )
    yield deals.filter(status=Deal.Status.LOST), "closed_at", owner, {"deals_lost": Count("pk")}

    recipients = CampaignRecipient.objects.filter(company=company)
    camp = ("campaign__channel_account_id", None, None)
    yield recipients, "sent_at", camp, {"campaign_sent": Count("pk")}
    yield recipients, "delivered_at", camp, {"campaign_delivered": Count("pk")}
    yield recipients, "replied_at", camp, {"campaign_replied": Count("pk")}
    yield recipients, "opted_out_at", camp, {"campaign_opted_out": Count("pk")}
    yield (
        recipients.filter(status=CampaignRecipient.Status.FAILED),
        "updated_at",
        camp,
        {"campaign_failed": Count("pk")},
    )


def compute(company, start: dt.date, end: dt.date) -> dict[tuple, dict]:
    """{(date, channel id, agent id, team id): {metric: number}} straight from the real tables."""
    tz = zone(company)
    low, high = day_start(company, start), day_start(company, end + dt.timedelta(days=1))
    found: dict[tuple, dict] = {}
    for rows, field, dims, numbers in _sources(company):
        fields = [d for d in dims if d]
        grouped = (
            rows.filter(**{f"{field}__gte": low, f"{field}__lt": high})
            .annotate(stat_day=TruncDate(field, tzinfo=tz))
            .order_by()
            .values("stat_day", *fields)
            .annotate(**numbers)
        )
        for row in grouped:
            key = (row["stat_day"], *(row[d] if d else None for d in dims))
            slot = found.setdefault(key, {})
            for name in numbers:
                value = row[name] or 0
                if isinstance(value, dt.timedelta):
                    value = max(0, int(value.total_seconds()))
                slot[name] = slot.get(name, 0) + value
    return found


# --- Stored days -----------------------------------------------------------------------------------
def rollup(company, start: dt.date, end: dt.date) -> int:
    """Count these days again and store them (never days after today). Returns the slices stored."""
    end = min(end, local_today(company))
    if start > end:
        return 0
    found = compute(company, start, end)
    with transaction.atomic():
        StatDay.objects.bulk_create(
            [StatDay(company=company, date=day) for day in days(start, end)], ignore_conflicts=True
        )
        # One rollup of a day at a time (the hourly task and a report may count the same day).
        list(
            StatDay.objects.select_for_update().filter(company=company, date__range=(start, end)).values("pk")
        )
        DailyStat.objects.filter(company=company, date__range=(start, end)).delete()
        DailyStat.objects.bulk_create(
            [
                DailyStat(
                    company=company,
                    date=key[0],
                    channel_account_id=key[1],
                    agent_id=key[2],
                    team_id=key[3],
                    **numbers,
                )
                for key, numbers in found.items()
            ],
            batch_size=1000,
        )
        StatDay.objects.filter(company=company, date__range=(start, end)).update(computed_at=timezone.now())
    return len(found)


def ensure_counted(company, start: dt.date, end: dt.date) -> None:
    """Count the days before today that were never counted, or were counted before they ended."""
    end = min(end, local_today(company) - dt.timedelta(days=1))
    if start > end:
        return
    done = {
        day
        for day, at in StatDay.objects.filter(company=company, date__range=(start, end)).values_list(
            "date", "computed_at"
        )
        if at >= day_start(company, day + dt.timedelta(days=1))
    }
    missing = [day for day in days(start, end) if day not in done]
    if missing:
        rollup(company, missing[0], missing[-1])


# --- Reading ---------------------------------------------------------------------------------------
class Slice:
    """Filters of a report: a channel, a team and / or an agent (ids, or None for all)."""

    def __init__(self, channel_id=None, team_id=None, agent_id=None):
        self.channel_id, self.team_id, self.agent_id = channel_id, team_id, agent_id

    def keeps(self, channel_id, agent_id, team_id) -> bool:
        return (
            (self.channel_id is None or channel_id == self.channel_id)
            and (self.team_id is None or team_id == self.team_id)
            and (self.agent_id is None or agent_id == self.agent_id)
        )

    def filter(self, qs: QuerySet) -> QuerySet:
        if self.channel_id is not None:
            qs = qs.filter(channel_account_id=self.channel_id)
        if self.team_id is not None:
            qs = qs.filter(team_id=self.team_id)
        if self.agent_id is not None:
            qs = qs.filter(agent_id=self.agent_id)
        return qs


def load(company, start: dt.date, end: dt.date, where: Slice | None = None) -> list[dict]:
    """Rows {date, channel_id, agent_id, team_id, <metrics>} of the period, filtered."""
    where = where or Slice()
    today = local_today(company)
    end = min(end, today)
    rows: list[dict] = []
    if start > end:
        return rows
    if start < today:
        past_end = min(end, today - dt.timedelta(days=1))
        ensure_counted(company, start, past_end)
        stored = where.filter(DailyStat.objects.filter(company=company, date__range=(start, past_end)))
        for row in stored.values("date", "channel_account_id", "agent_id", "team_id", *METRICS):
            row["channel_id"] = row.pop("channel_account_id")
            rows.append(row)
    if end >= today:
        for (day, channel_id, agent_id, team_id), numbers in compute(company, today, today).items():
            if where.keeps(channel_id, agent_id, team_id):
                rows.append(
                    {
                        "date": day,
                        "channel_id": channel_id,
                        "agent_id": agent_id,
                        "team_id": team_id,
                        **numbers,
                    }
                )
    return rows


class Totals(dict):
    """Added-up metrics, with the averages and rates reports show (None when nothing to divide)."""

    def __missing__(self, key):
        return Decimal("0") if key == "deals_won_value" else 0

    def __getattr__(self, name):
        if name in METRICS:
            return self[name]
        raise AttributeError(name)

    @staticmethod
    def _ratio(part, whole, scale=1):
        return None if not whole else part * scale / whole

    @property
    def avg_first_response(self):
        return self._ratio(self["first_response_seconds"], self["first_responses"])

    @property
    def avg_resolution(self):
        return self._ratio(self["resolution_seconds"], self["conversations_resolved"])

    @property
    def avg_ticket_resolution(self):
        return self._ratio(self["ticket_resolution_seconds"], self["tickets_resolved"])

    @property
    def sla_met_rate(self):
        return self._ratio(self["sla_tickets"] - self["sla_breached"], self["sla_tickets"], 100)

    @property
    def csat_score(self):
        """Share of ratings that were 4 or 5, in %."""
        return self._ratio(self["csat_good"], self["csat_answers"], 100)

    @property
    def csat_average(self):
        return self._ratio(self["csat_score_sum"], self["csat_answers"])

    @property
    def csat_response_rate(self):
        return self._ratio(self["csat_answers"], self["csat_sent"], 100)

    @property
    def win_rate(self):
        return self._ratio(self["deals_won"], self["deals_won"] + self["deals_lost"], 100)

    @property
    def delivery_rate(self):
        return self._ratio(self["campaign_delivered"], self["campaign_sent"], 100)

    @property
    def reply_rate(self):
        return self._ratio(self["campaign_replied"], self["campaign_sent"], 100)


def total(rows: Iterable[dict]) -> Totals:
    result = Totals()
    for row in rows:
        for name in METRICS:
            if row.get(name):
                result[name] += row[name]
    return result


def by_day(rows: Iterable[dict], start: dt.date, end: dt.date) -> list[tuple[dt.date, Totals]]:
    grouped: dict[dt.date, list] = defaultdict(list)
    for row in rows:
        grouped[row["date"]].append(row)
    return [(day, total(grouped.get(day, ()))) for day in days(start, end)]


def group(rows: Iterable[dict], dimension: str) -> dict:
    """{channel / agent / team id: Totals} (None = no channel / nobody / no team)."""
    grouped: dict = defaultdict(list)
    for row in rows:
        grouped[row[dimension]].append(row)
    return {key: total(items) for key, items in grouped.items()}


def change(current, previous) -> float | None:
    """Change in % from the previous period (None when there is nothing to compare with)."""
    if current is None or previous is None or not previous:
        return None
    return float((Decimal(str(current)) - Decimal(str(previous))) * 100 / Decimal(str(previous)))


# --- Scheduled -------------------------------------------------------------------------------------
def rollup_recent(day_count: int = 2) -> int:
    """For every company that can log in: count the last `day_count` days (today included)."""
    from apps.companies.models import Company

    done = 0
    for company in Company.objects.filter(status__in=Company.LOGIN_STATUSES).only("pk", "timezone"):
        today = local_today(company)
        rollup(company, today - dt.timedelta(days=day_count - 1), today)
        done += 1
    return done
