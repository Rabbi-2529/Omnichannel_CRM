"""Phase 9: reports and dashboards.

Done when: report numbers match counts from the raw tables. Every test below builds real rows
(conversations, messages, tickets, ratings, deals, campaign messages) on known days, counts them
again straight from those tables here, and compares with what the reports, the stored daily
numbers, the Excel file and the root reports say.
"""

import datetime as dt
import io
import sys
import types
import zoneinfo
from decimal import Decimal

import pytest
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.campaigns.models import Campaign, CampaignRecipient
from apps.channels.models import ChannelAccount
from apps.companies.models import FEATURES, Subscription
from apps.core.models import AuditLog
from apps.crm.models import Contact
from apps.inbox.models import Conversation, Message
from apps.rbac.models import Team
from apps.reports import platform, services, tasks
from apps.reports.models import DailyStat, StatDay
from apps.sales import services as sales_services
from apps.sales.models import Deal, Stage
from apps.tickets.models import CsatSurvey, SlaPolicy, Ticket

from .conftest import logged_in

DHAKA = zoneinfo.ZoneInfo("Asia/Dhaka")


def local(day: int, hour: int = 12, minute: int = 0, month: int = 12) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, minute, tzinfo=DHAKA)


class Clock:
    def __init__(self, monkeypatch):
        self.now = local(10, 15)  # today is 10 Dec 2026 in Dhaka
        monkeypatch.setattr(timezone, "now", lambda: self.now)


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


@pytest.fixture
def every_feature(plan):
    plan.features = dict.fromkeys(FEATURES, True)
    plan.max_channels = 10
    plan.save()
    return plan


def _stamp(model, obj, **times):
    model.objects.filter(pk=obj.pk).update(**times)
    obj.refresh_from_db()
    return obj


class World:
    """Rows on known days. Period "last 7 days" = 4–10 Dec; the one before = 27 Nov – 3 Dec."""

    def __init__(self, company, owner, make_user):
        self.company = company
        self.a1 = make_user(company, "agent")
        self.a2 = make_user(company, "agent")
        self.team, _ = Team.objects.get_or_create(company=company, name="Support")
        self.sms = ChannelAccount.objects.create(
            company=company, type="sms", name="SMS line", external_id="sms-1"
        )
        self.bot = ChannelAccount.objects.create(
            company=company, type="telegram", name="Bot", external_id="tg-1"
        )
        people = [Contact.objects.create(company=company, full_name=f"Customer {i}") for i in range(8)]

        def conversation(contact, channel, created, agent=None, team=None, first=None, resolved=None):
            row = Conversation.objects.create(
                company=company,
                contact=contact,
                channel_account=channel,
                assigned_to=agent,
                team=team,
                status=Conversation.Status.RESOLVED if resolved else Conversation.Status.OPEN,
                waiting_since=None if (resolved or first) else created,
            )
            return _stamp(
                Conversation, row, created_at=created, first_response_at=first, resolved_at=resolved
            )

        def message(conv, when, direction, sender, user=None, kind=Message.Kind.TEXT):
            row = Message.objects.create(
                company=company,
                conversation=conv,
                channel_account=conv.channel_account,
                direction=direction,
                sender_type=sender,
                sender_user=user,
                kind=kind,
                body="hello",
            )
            return _stamp(Message, row, created_at=when)

        IN, OUT = Message.Direction.IN, Message.Direction.OUT
        S = Message.Sender
        # c1: SMS, agent 1, team; reply after 5 minutes, resolved after 2 hours (7 Dec)
        self.c1 = conversation(
            people[0],
            self.sms,
            local(7, 10),
            self.a1,
            self.team,
            first=local(7, 10, 5),
            resolved=local(7, 12),
        )
        message(self.c1, local(7, 10), IN, S.CONTACT)
        message(self.c1, local(7, 10, 1), OUT, S.BOT)
        message(self.c1, local(7, 10, 5), OUT, S.USER, self.a1)
        message(self.c1, local(7, 10, 6), OUT, S.USER, self.a1, kind=Message.Kind.NOTE)  # never counted
        # c2: SMS, agent 2; starts 23:30 on 8 Dec (still 8 Dec in Dhaka), first reply after midnight
        self.c2 = conversation(people[1], self.sms, local(8, 23, 30), self.a2, first=local(9, 0, 30))
        message(self.c2, local(8, 23, 30), IN, S.CONTACT)
        message(self.c2, local(9, 0, 10), IN, S.CONTACT)
        message(self.c2, local(9, 0, 30), OUT, S.USER, self.a2)
        # c3: bot, agent 1, team; 00:15 on 9 Dec (in UTC still 8 Dec), resolved today
        self.c3 = conversation(
            people[2],
            self.bot,
            local(9, 0, 15),
            self.a1,
            self.team,
            first=local(10, 8, 55),
            resolved=local(10, 9),
        )
        message(self.c3, local(9, 0, 15), IN, S.CONTACT)
        message(self.c3, local(10, 8, 55), OUT, S.USER, self.a1)
        # c4: bot, nobody assigned, today, waiting
        self.c4 = conversation(people[3], self.bot, local(10, 8))
        message(self.c4, local(10, 8), IN, S.CONTACT)
        # c5: 1 Dec, the period before
        self.c5 = conversation(
            people[4], self.sms, local(1), self.a2, first=local(1, 12, 10), resolved=local(1, 14)
        )
        message(self.c5, local(1), IN, S.CONTACT)

        # Tickets
        policy = SlaPolicy.objects.create(company=company, name="Default", targets={})
        self.t1 = Ticket.objects.create(
            company=company,
            number=1,
            subject="Late reply",
            contact=people[0],
            conversation=self.c1,
            assigned_to=self.a1,
            team=self.team,
            priority=Ticket.Priority.HIGH,
            status=Ticket.Status.RESOLVED,
            sla_policy=policy,
            first_response_breached=True,
        )
        _stamp(Ticket, self.t1, created_at=local(7, 11), resolved_at=local(8, 11))
        self.t2 = Ticket.objects.create(
            company=company,
            number=2,
            subject="Still open",
            contact=people[1],
            assigned_to=self.a2,
            priority=Ticket.Priority.URGENT,
            status=Ticket.Status.OPEN,
            sla_policy=policy,
            resolve_breached=True,
        )
        _stamp(Ticket, self.t2, created_at=local(9, 9))
        self.t3 = Ticket.objects.create(
            company=company,
            number=3,
            subject="On time",
            contact=people[2],
            conversation=self.c3,
            assigned_to=self.a1,
            priority=Ticket.Priority.NORMAL,
            status=Ticket.Status.RESOLVED,
            sla_policy=policy,
        )
        _stamp(Ticket, self.t3, created_at=local(9, 12), resolved_at=local(10, 9))

        # Ratings
        s1 = CsatSurvey.objects.create(
            company=company,
            ticket=self.t1,
            conversation=self.c1,
            contact=people[0],
            agent=self.a1,
            rating=5,
            comment="Great help",
        )
        _stamp(CsatSurvey, s1, created_at=local(8, 11), answered_at=local(8, 12))
        s2 = CsatSurvey.objects.create(
            company=company,
            conversation=self.c3,
            contact=people[2],
            agent=self.a1,
            rating=2,
            comment="Slow",
        )
        _stamp(CsatSurvey, s2, created_at=local(10, 9, 5), answered_at=local(10, 9, 30))
        s3 = CsatSurvey.objects.create(
            company=company, conversation=self.c2, contact=people[1], agent=self.a2
        )
        _stamp(CsatSurvey, s3, created_at=local(9, 1))

        # Deals
        pipeline = sales_services.default_pipeline(company)
        stages = list(Stage.objects.filter(pipeline=pipeline).order_by("sort_order", "id"))
        first_open = next(s for s in stages if s.kind == Stage.Kind.OPEN)
        won = next(s for s in stages if s.kind == Stage.Kind.WON)
        lost = next(s for s in stages if s.kind == Stage.Kind.LOST)
        self.d1 = Deal.objects.create(
            company=company,
            title="Open one",
            pipeline=pipeline,
            stage=first_open,
            value=Decimal("1000"),
            owner=self.a1,
            expected_close=dt.date(2026, 12, 20),
        )
        _stamp(Deal, self.d1, created_at=local(7))
        self.d2 = Deal.objects.create(
            company=company,
            title="Won one",
            pipeline=pipeline,
            stage=won,
            status=Deal.Status.WON,
            value=Decimal("5000"),
            owner=self.a1,
        )
        _stamp(Deal, self.d2, created_at=local(6), closed_at=local(9))
        self.d3 = Deal.objects.create(
            company=company,
            title="Lost one",
            pipeline=pipeline,
            stage=lost,
            status=Deal.Status.LOST,
            value=Decimal("2000"),
            owner=self.a2,
            lost_reason="Price",
        )
        _stamp(Deal, self.d3, created_at=local(8), closed_at=local(10, 10))

        # Campaign messages
        campaign = Campaign.objects.create(
            company=company, name="December", channel_account=self.sms, status="done"
        )
        R = CampaignRecipient.Status
        r1 = CampaignRecipient.objects.create(
            company=company, campaign=campaign, contact=people[5], address="1", status=R.DELIVERED
        )
        _stamp(
            CampaignRecipient, r1, sent_at=local(8, 10), delivered_at=local(8, 11), replied_at=local(9, 12)
        )
        r2 = CampaignRecipient.objects.create(
            company=company, campaign=campaign, contact=people[6], address="2", status=R.FAILED
        )
        _stamp(CampaignRecipient, r2, updated_at=local(8, 10))
        r3 = CampaignRecipient.objects.create(
            company=company, campaign=campaign, contact=people[7], address="3", status=R.SENT
        )
        _stamp(CampaignRecipient, r3, sent_at=local(9, 10), opted_out_at=local(9, 11))


@pytest.fixture
def world(company, owner, make_user, every_feature, clock):
    return World(company, owner, make_user)


def raw_numbers(company, start: dt.date, end: dt.date, *, channel=None, agent=None, team=None) -> dict:
    """The same numbers, counted here straight from the tables (no code of apps/reports)."""
    low = dt.datetime.combine(start, dt.time.min, tzinfo=DHAKA)
    high = dt.datetime.combine(end + dt.timedelta(days=1), dt.time.min, tzinfo=DHAKA)

    def inside(qs, field):
        return qs.filter(**{f"{field}__gte": low, f"{field}__lt": high})

    def secs(qs, field):
        return int(sum((getattr(o, field) - o.created_at).total_seconds() for o in qs))

    conv = Conversation.objects.filter(company=company)
    if channel:
        conv = conv.filter(channel_account=channel)
    if agent:
        conv = conv.filter(assigned_to=agent)
    if team:
        conv = conv.filter(team=team)
    msgs = Message.objects.filter(company=company).exclude(kind=Message.Kind.NOTE)
    if channel:
        msgs = msgs.filter(channel_account=channel)
    if team:
        msgs = msgs.filter(conversation__team=team)
    incoming = msgs.filter(direction="in")
    replies = msgs.filter(direction="out", sender_type="user")
    if agent:
        incoming = incoming.filter(conversation__assigned_to=agent)
        replies = replies.filter(sender_user=agent)
    resolved = inside(conv, "resolved_at")
    first = inside(conv, "first_response_at")
    tickets = Ticket.objects.filter(company=company)
    if channel:
        tickets = tickets.filter(conversation__channel_account=channel)
    if agent:
        tickets = tickets.filter(assigned_to=agent)
    if team:
        tickets = tickets.filter(team=team)
    done = inside(tickets, "resolved_at")
    surveys = CsatSurvey.objects.filter(company=company)
    if agent:
        surveys = surveys.filter(agent=agent)
    if channel:
        surveys = surveys.filter(conversation__channel_account=channel)
    answered = inside(surveys.filter(rating__isnull=False), "answered_at")
    deals = Deal.objects.filter(company=company)
    if agent:
        deals = deals.filter(owner=agent)
    return {
        "conversations_new": inside(conv, "created_at").count(),
        "conversations_resolved": resolved.count(),
        "resolution_seconds": secs(resolved, "resolved_at"),
        "first_responses": first.count(),
        "first_response_seconds": secs(first, "first_response_at"),
        "messages_in": inside(incoming, "created_at").count(),
        "messages_out": inside(replies, "created_at").count(),
        "tickets_new": inside(tickets, "created_at").count(),
        "tickets_resolved": done.count(),
        "sla_tickets": done.filter(sla_policy__isnull=False).count(),
        "sla_breached": done.filter(Q(first_response_breached=True) | Q(resolve_breached=True)).count(),
        "csat_sent": inside(surveys, "created_at").count(),
        "csat_answers": answered.count(),
        "csat_good": answered.filter(rating__gte=4).count(),
        "deals_new": inside(deals, "created_at").count(),
        "deals_won": inside(deals.filter(status="won"), "closed_at").count(),
        "deals_won_value": sum(
            (d.value for d in inside(deals.filter(status="won"), "closed_at")), Decimal("0")
        ),
        "deals_lost": inside(deals.filter(status="lost"), "closed_at").count(),
        "campaign_sent": inside(CampaignRecipient.objects.filter(company=company), "sent_at").count(),
        "campaign_delivered": inside(
            CampaignRecipient.objects.filter(company=company), "delivered_at"
        ).count(),
        "campaign_replied": inside(CampaignRecipient.objects.filter(company=company), "replied_at").count(),
        "campaign_opted_out": inside(
            CampaignRecipient.objects.filter(company=company), "opted_out_at"
        ).count(),
    }


def assert_same(totals, expected):
    found = {name: totals[name] for name in expected}
    assert found == expected


WEEK = (dt.date(2026, 12, 4), dt.date(2026, 12, 10))


# --- Done when: the numbers match the tables ----------------------------------------------------
def test_report_numbers_match_the_raw_tables(world, company):
    expected = raw_numbers(company, *WEEK)
    # sanity: the world really has something in every group
    assert (
        expected["conversations_new"] == 4 and expected["messages_in"] == 5 and expected["messages_out"] == 3
    )
    assert (
        expected["sla_breached"] == 1
        and expected["csat_answers"] == 2
        and expected["deals_won_value"] == 5000
    )
    assert expected["campaign_sent"] == 2

    totals = services.total(services.load(company, *WEEK))
    assert_same(totals, expected)
    assert totals.messages_auto == 1  # the bot's message; the internal note is never counted
    assert totals.campaign_failed == 1

    # The day is the company's day: 23:30 on 8 Dec and 00:15 on 9 Dec are on those days
    days = dict(services.by_day(services.load(company, *WEEK), *WEEK))
    assert days[dt.date(2026, 12, 8)].conversations_new == 1
    assert days[dt.date(2026, 12, 9)].conversations_new == 1
    assert days[dt.date(2026, 12, 9)].messages_in == 2  # 00:10 and 00:15

    # The period before (27 Nov – 3 Dec) has only c5
    previous = services.total(services.load(company, dt.date(2026, 11, 27), dt.date(2026, 12, 3)))
    assert_same(previous, raw_numbers(company, dt.date(2026, 11, 27), dt.date(2026, 12, 3)))
    assert previous.conversations_new == 1


@pytest.mark.parametrize("which", ["sms", "bot", "a1", "a2", "team"])
def test_filtered_numbers_match_the_raw_tables(world, company, which):
    target = getattr(world, which)
    if which in ("sms", "bot"):
        where, raw = services.Slice(channel_id=target.pk), {"channel": target}
    elif which == "team":
        where, raw = services.Slice(team_id=target.pk), {"team": target}
    else:
        where, raw = services.Slice(agent_id=target.pk), {"agent": target}
    expected = raw_numbers(company, *WEEK, **raw)
    totals = services.total(services.load(company, *WEEK, where))
    names = [
        "conversations_new",
        "conversations_resolved",
        "resolution_seconds",
        "first_responses",
        "first_response_seconds",
        "messages_in",
        "messages_out",
        "tickets_new",
        "tickets_resolved",
        "sla_tickets",
        "sla_breached",
        "csat_answers",
        "csat_good",
    ]
    if which in ("a1", "a2"):
        names += ["deals_new", "deals_won", "deals_won_value", "deals_lost", "csat_sent"]
    if which in ("sms", "bot"):
        names += ["csat_sent"]
    assert_same(totals, {n: expected[n] for n in names})


def test_stored_days_equal_a_fresh_count_and_today_is_always_live(world, company, clock):
    services.load(company, *WEEK)  # counts and stores 4–9 Dec (never today)
    stored_days = set(StatDay.objects.filter(company=company).values_list("date", flat=True))
    assert stored_days == {dt.date(2026, 12, d) for d in range(4, 10)}
    assert not DailyStat.objects.filter(company=company, date=dt.date(2026, 12, 10)).exists()
    stored = services.total(DailyStat.objects.filter(company=company).values(*services.METRICS))
    fresh = services.total(
        {"date": k[0], **v}
        for k, v in services.compute(company, dt.date(2026, 12, 4), dt.date(2026, 12, 9)).items()
    )
    assert stored == fresh

    # Something new today shows at once (today is never read from the table)
    Conversation.objects.create(
        company=company,
        contact=Contact.objects.create(company=company, full_name="New"),
        channel_account=world.bot,
    )
    assert services.total(services.load(company, *WEEK)).conversations_new == 5


def test_a_day_counted_before_it_ended_is_counted_again(world, company, clock):
    clock.now = local(9, 12)
    services.rollup(company, dt.date(2026, 12, 9), dt.date(2026, 12, 9))  # counted at noon of 9 Dec
    clock.now = local(10, 15)
    late = Conversation.objects.create(
        company=company,
        contact=Contact.objects.create(company=company, full_name="Evening"),
        channel_account=world.bot,
    )
    _stamp(Conversation, late, created_at=local(9, 18))
    day = services.total(services.load(company, dt.date(2026, 12, 9), dt.date(2026, 12, 9)))
    assert (
        day.conversations_new
        == raw_numbers(company, dt.date(2026, 12, 9), dt.date(2026, 12, 9))["conversations_new"]
        == 2  # 00:15 and the late one at 18:00
    )


def test_hourly_and_nightly_tasks_store_recent_days(world, company, other_company):
    tasks.rollup_recent()
    assert set(StatDay.objects.filter(company=company).values_list("date", flat=True)) == {
        dt.date(2026, 12, 9),
        dt.date(2026, 12, 10),
    }
    tasks.rollup_nightly()
    assert StatDay.objects.filter(company=company).count() == services.REFRESH_DAYS
    # Each company only ever has its own rows
    assert not DailyStat.objects.filter(company=other_company).exclude(conversations_new=0).exists()
    nine = DailyStat.objects.filter(company=company, date=dt.date(2026, 12, 9))
    assert sum(nine.values_list("conversations_new", flat=True)) == 1


# --- Pages ----------------------------------------------------------------------------------------
def _tiles(response) -> dict:
    return {str(t.label): t for t in response.context["report"].tiles}


def test_report_pages_show_the_numbers_of_the_tables(world, company, owner):
    client = logged_in(owner)
    expected = raw_numbers(company, *WEEK)
    response = client.get(reverse("app:reports"), {"period": "7d"})
    assert response.status_code == 200
    tiles = _tiles(response)
    assert tiles["New conversations"].value == expected["conversations_new"] == 4
    assert tiles["Resolved"].value == expected["conversations_resolved"]
    assert (
        tiles["Average first reply"].value == expected["first_response_seconds"] / expected["first_responses"]
    )
    assert tiles["Satisfaction"].value == 50  # one 5 and one 2
    assert tiles["SLA met"].value == 50  # t1 late, t3 on time
    assert tiles["Won"].value == Decimal("5000")
    assert tiles["New conversations"].delta == 300  # 4 against 1 the week before
    page = response.content.decode()
    assert "chart-data-per-day" in page and "Conversations per day" in page

    for name in (
        "app:reports_conversations",
        "app:reports_agents",
        "app:reports_helpdesk",
        "app:reports_csat",
        "app:reports_sales",
        "app:reports_campaigns",
    ):
        assert client.get(reverse(name), {"period": "30d"}).status_code == 200, name

    helpdesk = _tiles(client.get(reverse("app:reports_helpdesk"), {"period": "7d"}))
    assert (
        helpdesk["Open tickets"].value
        == Ticket.objects.filter(company=company, status__in=["open", "pending"]).count()
    )
    assert helpdesk["Late tickets"].value == 1
    convs = _tiles(client.get(reverse("app:reports_conversations"), {"period": "7d"}))
    assert (
        convs["Open conversations"].value
        == Conversation.objects.filter(company=company, status="open").count()
        == 2
    )
    assert convs["Nobody assigned"].value == 1
    sales = client.get(reverse("app:reports_sales"), {"period": "7d"})
    sales_tiles = _tiles(sales)
    assert sales_tiles["Open value"].value == Decimal("1000")
    assert sales_tiles["Win rate"].value == 50
    lost = next(t for t in sales.context["report"].tables if t.key == "lost-reasons")
    assert lost.rows == [["Price", 1, Decimal("2000.00")]]
    campaigns = client.get(reverse("app:reports_campaigns"), {"period": "7d"})
    table = next(t for t in campaigns.context["report"].tables if t.key == "campaigns")
    assert table.rows == [["December", "SMS line", "Sent", 2, 1, 1, 1, 1]]
    csat = client.get(reverse("app:reports_csat"), {"period": "7d"})
    ratings = next(c for c in csat.context["report"].charts if c.key == "ratings")
    assert dict(ratings.items) == {"5 ★": 1, "4 ★": 0, "3 ★": 0, "2 ★": 1, "1 ★": 0}


def test_filters_and_periods(world, company, owner, other_company):
    client = logged_in(owner)
    url = reverse("app:reports")
    sms = _tiles(client.get(url, {"period": "7d", "channel": world.sms.public_id}))
    assert (
        sms["New conversations"].value
        == raw_numbers(company, *WEEK, channel=world.sms)["conversations_new"]
        == 2
    )
    mine = _tiles(client.get(url, {"period": "7d", "agent": world.a1.public_id}))
    assert mine["New conversations"].value == 2
    # Another company's channel is not a filter here: ignored, never an error or a leak
    theirs = ChannelAccount.objects.create(company=other_company, type="sms", name="Theirs", external_id="x")
    response = client.get(url, {"period": "7d", "channel": theirs.public_id})
    assert response.status_code == 200 and _tiles(response)["New conversations"].value == 4
    # Dates I choose
    response = client.get(url, {"period": "custom", "start": "2026-12-09", "end": "2026-12-09"})
    ask = response.context["ask"]
    assert (ask.start, ask.end, ask.prev_start) == (
        dt.date(2026, 12, 9),
        dt.date(2026, 12, 9),
        dt.date(2026, 12, 8),
    )
    assert _tiles(response)["New conversations"].value == 1
    response = client.get(url, {"period": "custom", "start": "2020-01-01", "end": "2030-01-01"})
    ask = response.context["ask"]
    assert ask.end == dt.date(2026, 12, 10) and (ask.end - ask.start).days == services.MAX_DAYS - 1
    assert client.get(url, {"period": "nonsense", "start": "x"}).status_code == 200


def test_an_agent_sees_only_their_own_numbers(world, company):
    client = logged_in(world.a1)
    response = client.get(reverse("app:reports"), {"period": "7d", "agent": world.a2.public_id})
    assert response.status_code == 200
    assert "agent" not in response.context["form"].fields
    tiles = _tiles(response)
    assert (
        tiles["New conversations"].value == raw_numbers(company, *WEEK, agent=world.a1)["conversations_new"]
    )
    agents = client.get(reverse("app:reports_agents"), {"period": "7d"}).context["report"].tables[0]
    assert [row[0] for row in agents.rows] == [world.a1.full_name]
    # Campaign numbers belong to no agent; exports need their own permission
    assert client.get(reverse("app:reports_campaigns")).status_code == 403
    assert "reports_campaigns" not in str([p.url_name for p in response.context["pages"]])
    assert client.get(reverse("app:reports"), {"export": "xlsx"}).status_code == 403


def test_excel_export_has_the_same_numbers(world, company, owner):
    from openpyxl import load_workbook

    response = logged_in(owner).get(reverse("app:reports_conversations"), {"period": "7d", "export": "xlsx"})
    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/vnd.openxmlformats")
    book = load_workbook(io.BytesIO(response.content))
    summary = {row[0]: row[1] for row in book["Summary"].iter_rows(values_only=True) if row and row[0]}
    assert summary["New conversations"] == raw_numbers(company, *WEEK)["conversations_new"]
    by_channel = book["By channel"]
    rows = {row[0]: row for row in by_channel.iter_rows(min_row=2, values_only=True)}
    assert rows["SMS line"][1] == raw_numbers(company, *WEEK, channel=world.sms)["conversations_new"]
    assert AuditLog.objects.filter(action="reports.exported", company=company).exists()


def test_pdf_export(world, owner, monkeypatch):
    client = logged_in(owner)
    url = reverse("app:reports")
    monkeypatch.setitem(sys.modules, "weasyprint", None)  # not installed: a page ready to print
    response = client.get(url, {"period": "7d", "export": "pdf"})
    assert response.status_code == 200 and "report-print.js" in response.content.decode()

    fake = types.ModuleType("weasyprint")

    class HTML:
        def __init__(self, string, base_url):
            assert "New conversations" in string and "report-print.js" not in string

        def write_pdf(self):
            return b"%PDF-1.7 fake"

    fake.HTML = HTML
    monkeypatch.setitem(sys.modules, "weasyprint", fake)
    response = client.get(url, {"period": "7d", "export": "pdf"})
    assert response["Content-Type"] == "application/pdf" and response.content.startswith(b"%PDF")


def test_reports_follow_the_plan(world, company, owner, plan):
    plan.features = {"sms": True}
    plan.save()
    company.refresh_from_db()
    client = logged_in(owner)
    response = client.get(reverse("app:reports"))
    assert response.status_code == 200
    assert {"Satisfaction", "SLA met", "Won"}.isdisjoint(_tiles(response))
    keys = [p.key for p in response.context["pages"]]
    assert keys == ["overview", "conversations", "agents"]
    for name in ("app:reports_helpdesk", "app:reports_csat", "app:reports_sales", "app:reports_campaigns"):
        assert client.get(reverse(name)).status_code == 403


def test_dashboard_card_is_live(world, company, owner):
    client = logged_in(owner)
    page = client.get(reverse("app:dashboard")).content.decode()
    assert reverse("app:reports_card") in page and 'hx-trigger="load"' in page
    response = client.get(reverse("app:reports_card"))
    html = response.content.decode()
    assert 'data-rt-refresh="inbox.conversation"' in html and 'hx-trigger="load"' not in html
    tiles = {str(t.label): t.value for t in response.context["tiles"]}
    assert tiles["New conversations"] == raw_numbers(company, *WEEK)["conversations_new"]


def test_menu_shows_reports(world, owner):
    page = logged_in(owner).get(reverse("app:dashboard")).content.decode()
    assert reverse("app:reports") in page


# --- Root: platform reports -------------------------------------------------------------------------
def test_root_platform_reports_match_the_tables(world, company, other_company, root_user, plan, no_root_2fa):
    now = timezone.now()
    Subscription.objects.filter(company__in=[company, other_company]).update(
        status=Subscription.Status.EXPIRED
    )
    Subscription.objects.create(
        company=company,
        plan=plan,
        status=Subscription.Status.ACTIVE,
        starts_at=now - dt.timedelta(days=10),
        ends_at=now + dt.timedelta(days=355),
        price=Decimal("12000"),
    )
    Subscription.objects.create(
        company=other_company,
        plan=plan,
        status=Subscription.Status.ACTIVE,
        starts_at=now - dt.timedelta(days=10),
        ends_at=now + dt.timedelta(days=20),
        price=Decimal("500"),
    )
    client = logged_in(root_user)
    response = client.get(reverse("root:reports"))
    assert response.status_code == 200
    tiles = _tiles(response)
    assert tiles["Monthly revenue"].value == Decimal("1500.00")  # 12,000 over 12 months + 500 a month
    assert tiles["Paying companies"].value == 2
    month = platform.month_start()
    raw_messages = (
        Message.objects.filter(created_at__gte=month).exclude(kind="note").count()
        + CampaignRecipient.objects.filter(sent_at__gte=month).count()
    )
    assert tiles["Messages this month"].value == raw_messages
    booked = next(c for c in response.context["report"].charts if c.key == "booked")
    # Both started on 30 Nov (10 days before "today", 10 Dec): booked in November
    assert booked.series[0][1][-2:] == [Decimal("12500"), Decimal("0")]

    rows = client.get(
        reverse("root:reports"),
        {"draw": 1, "start": 0, "length": 25, "order[0][column]": 5, "order[0][dir]": "desc"},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    ).json()["data"]
    assert "Alpha Ltd" in rows[0]["0"]
    assert f"{raw_messages:,}" in rows[0]["5"] or str(raw_messages) in rows[0]["5"]
    usage = platform.company_usage(company)
    assert usage["channels"] == ChannelAccount.objects.filter(company=company).count() == 2
    assert usage["messages"] == raw_messages
    assert client.get(reverse("root:reports"), {"export": "xlsx"})["Content-Type"].startswith(
        "application/vnd.openxmlformats"
    )


def test_root_reports_need_the_permission(company, make_user, no_root_2fa):
    from apps.accounts.models import User
    from apps.rbac.services import get_or_create_root_roles

    support = User.objects.create_root_user(
        "support@platform.test",
        "Support Person",
        password="x-Very-long-pass-1",
        role=get_or_create_root_roles()["support"],
    )
    assert logged_in(support).get(reverse("root:reports")).status_code == 403
