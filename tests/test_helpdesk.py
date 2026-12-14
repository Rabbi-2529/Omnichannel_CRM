"""Helpdesk (Phase 7): business hours, SLA timers and alerts, ticket pages and the rating link.

Times are set by patching django.utils.timezone.now. The default business hours are Sunday to
Thursday 10:00-18:00 in Asia/Dhaka. 1 January 2026 is a Thursday.
"""

import datetime as dt
import zoneinfo

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from apps.channels import services as channel_services
from apps.channels.adapters.base import InboundMessage
from apps.companies import hours
from apps.crm.models import Activity, Contact
from apps.inbox import services as inbox
from apps.inbox.models import ConversationEvent
from apps.notifications.models import Notification
from apps.tickets import services
from apps.tickets.models import CsatSurvey, Ticket

from .conftest import logged_in

DHAKA = zoneinfo.ZoneInfo("Asia/Dhaka")


def at(day: int, hour: int, minute: int = 0, month: int = 1) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, minute, tzinfo=DHAKA)


class Clock:
    def __init__(self, monkeypatch):
        self.now = at(1, 9)
        monkeypatch.setattr(timezone, "now", lambda: self.now)

    def set(self, value: dt.datetime) -> None:
        self.now = value


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


@pytest.fixture
def features(plan):
    plan.features = {"helpdesk": True, "telegram": True, "website_chat": True}
    plan.max_channels = 10
    plan.save()
    return plan


# --- Business hours ---------------------------------------------------------------------------------
def test_business_minutes_skip_nights_weekends_and_holidays(company):
    thursday_5pm = at(1, 17)
    # 1 hour on Thursday, Friday and Saturday closed, 1 hour on Sunday
    assert hours.add_business_minutes(company, thursday_5pm, 120) == at(4, 11)
    assert hours.business_seconds_between(company, thursday_5pm, at(4, 11)) == 2 * 3600
    assert hours.business_seconds_between(company, at(4, 11), thursday_5pm) == -2 * 3600
    # starting at night counts from the next opening
    assert hours.add_business_minutes(company, at(4, 3), 30) == at(4, 10, 30)

    company.settings.holidays = [{"date": "2026-01-04", "name": "Holiday"}]
    company.settings.save()
    company.refresh_from_db()
    assert hours.add_business_minutes(company, thursday_5pm, 120) == at(5, 11)
    assert not hours.is_open(company, at(4, 12))
    assert hours.is_open(company, at(5, 12))


def test_no_business_hours_means_round_the_clock_and_24_00_works(company):
    company.settings.business_hours = {}
    company.settings.save()
    company.refresh_from_db()
    assert hours.add_business_minutes(company, at(1, 17), 120) == at(1, 19)

    company.settings.business_hours = {"thu": [["20:00", "24:00"]], "fri": [["00:00", "02:00"]]}
    company.settings.save()
    company.refresh_from_db()
    assert hours.add_business_minutes(company, at(1, 23), 120) == at(2, 1)


# --- SLA (Done when: timers count only business hours and fire breach alerts) ------------------------
def test_ticket_sla_counts_only_business_hours(company, owner, features, clock):
    clock.set(at(1, 17))  # Thursday 5 pm
    ticket = services.create_ticket(company, data={"subject": "Router broken"}, by=owner)
    assert ticket.number == 1 and ticket.code == "TCK-000001"
    # normal: first answer in 4 business hours, solved in 24 business hours
    assert ticket.first_response_due == at(4, 13)  # Thu 1h + Sun 3h
    assert ticket.resolve_due == at(6, 17)  # Thu 1h + Sun 8h + Mon 8h + Tue 7h
    assert ticket.sla_state("first") == "on_track"

    # Making it urgent counts again from the start: 30 min / 4 h
    services.set_priority(ticket, "urgent", by=owner)
    ticket.refresh_from_db()
    assert ticket.first_response_due == at(1, 17, 30)
    assert ticket.resolve_due == at(4, 13)


def test_waiting_for_the_customer_pauses_the_solve_clock(company, owner, features, clock):
    clock.set(at(4, 10))  # Sunday 10:00
    ticket = services.create_ticket(company, data={"subject": "Refund"}, by=owner)
    assert ticket.resolve_due == at(6, 18)  # 3 full business days

    services.first_response(ticket, at=at(4, 11))  # we asked the customer something
    clock.set(at(4, 12))  # 2 business hours used, 22 left
    services.set_status(ticket, Ticket.Status.PENDING, by=owner)
    ticket.refresh_from_db()
    assert ticket.sla_paused_at == at(4, 12) and ticket.sla_resolve_left == 22 * 3600
    clock.set(at(7, 12))  # long after the old due time: still "paused", not missed
    assert ticket.sla_state("resolve") == "paused"
    assert services.check_sla(at(7, 12))["breached"] == 0

    services.set_status(ticket, Ticket.Status.OPEN, by=owner)
    ticket.refresh_from_db()
    # Wed 12:00 + 22 business hours = Wed 6h + Thu 8h + Sun 8h
    assert ticket.resolve_due == at(11, 18) and ticket.sla_paused_at is None


def test_breach_alert_fires_once_with_a_warning_before(company, owner, agent, features, clock):
    clock.set(at(4, 10))
    ticket = services.create_ticket(
        company, data={"subject": "Down", "priority": "urgent", "assigned_to": agent}, by=owner
    )
    assert ticket.first_response_due == at(4, 10, 30)
    Notification.objects.all().delete()

    assert services.check_sla(at(4, 10, 10)) == {"warned": 0, "breached": 0}
    assert services.check_sla(at(4, 10, 16)) == {"warned": 1, "breached": 0}
    warning = Notification.objects.get(user=agent)
    assert warning.kind == "sla_warning" and "TCK-000001" in warning.title

    clock.set(at(4, 10, 31))
    assert services.check_sla(at(4, 10, 31)) == {"warned": 0, "breached": 1}
    alerts = Notification.objects.filter(kind="sla_breach")
    assert set(alerts.values_list("user", flat=True)) == {agent.pk, owner.pk}  # handler and managers
    assert services.check_sla(at(4, 10, 45))["breached"] == 0  # once only
    ticket.refresh_from_db()
    assert ticket.first_response_breached and ticket.sla_state("first") == "breached"
    assert Activity.objects.filter(ticket=ticket, data__event="sla_breached").exists()
    # the late answer still counts as the first response, marked as late
    services.first_response(ticket, at=at(4, 11))
    ticket.refresh_from_db()
    assert ticket.first_response_at == at(4, 11) and ticket.sla_state("first") == "breached"


def test_agent_reply_in_the_conversation_is_the_first_response(company, owner, agent, features, clock):
    clock.set(at(4, 10))
    telegram = channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:A"},
        settings={},
        external_id="tg-1",
        by=owner,
    )
    message = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="9",
            name="Lina",
            provider_message_id="9:1",
            body="My bill is wrong",
        ),
    )
    conversation = message.conversation
    ticket = services.ticket_from_conversation(conversation, by=agent)
    assert ticket.subject == "My bill is wrong" and ticket.source == "conversation"
    assert conversation.events.filter(kind=ConversationEvent.Kind.TICKET).exists()

    clock.set(at(4, 10, 20))
    inbox.send_message(conversation, user=agent, body="Checking it now")
    ticket.refresh_from_db()
    assert ticket.first_response_at == at(4, 10, 20) and ticket.sla_state("first") == "met"


# --- CSAT ---------------------------------------------------------------------------------------------
def test_rating_link_after_resolve_saves_only_on_submit(company, owner, agent, features):
    telegram = channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:A"},
        settings={},
        external_id="tg-2",
        by=owner,
    )
    message = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="8",
            name="Rafi",
            provider_message_id="8:1",
            body="Help",
        ),
    )
    ticket = services.ticket_from_conversation(message.conversation, by=agent)
    services.set_status(ticket, Ticket.Status.RESOLVED, by=agent)

    survey = CsatSurvey.objects.get(ticket=ticket)
    assert survey.sent_via == "conversation" and survey.agent == agent
    bot_message = message.conversation.messages.filter(sender_type="bot").latest("id")
    url = reverse("public:csat", args=[survey.token])
    assert url in bot_message.body

    from django.test import Client

    client = Client(enforce_csrf_checks=False)
    page = client.get(url, {"r": "5"})  # a link preview or mail scanner opening it
    assert page.status_code == 200
    survey.refresh_from_db()
    assert survey.rating is None

    done = client.post(url, {"rating": "4", "comment": "Quick help"})
    assert done.status_code == 302 and done["Location"].endswith("?thanks=1")
    survey.refresh_from_db()
    ticket.refresh_from_db()
    assert survey.rating == 4 and ticket.csat_rating == 4
    assert Activity.objects.filter(ticket=ticket, data__event="csat").exists()
    assert Notification.objects.filter(user=agent, title__contains="★★★★☆").exists()
    assert client.get(reverse("public:csat", args=["nope"])).status_code == 404


def test_rating_by_email_when_the_ticket_has_no_conversation(
    company, owner, features, django_capture_on_commit_callbacks
):
    contact = Contact.objects.create(company=company, full_name="Mina", email="mina@example.com")
    ticket = services.create_ticket(company, data={"subject": "Invoice", "contact": contact}, by=owner)
    with django_capture_on_commit_callbacks(execute=True):
        services.set_status(ticket, Ticket.Status.RESOLVED, by=owner)
    survey = CsatSurvey.objects.get(ticket=ticket)
    assert survey.sent_via == "email"
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["mina@example.com"]
    assert reverse("public:csat", args=[survey.token]) in mail.outbox[0].body

    company.settings.csat_on_tickets = False
    company.settings.save()
    second = services.create_ticket(company, data={"subject": "Again", "contact": contact}, by=owner)
    services.set_status(second, Ticket.Status.RESOLVED, by=owner)
    assert not CsatSurvey.objects.filter(ticket=second).exists()


# --- Numbers, pages and access ---------------------------------------------------------------------------
def test_ticket_numbers_are_per_company(company, other_company, owner, features):
    first = services.create_ticket(company, data={"subject": "A"}, by=owner)
    second = services.create_ticket(company, data={"subject": "B"}, by=owner)
    other = services.create_ticket(other_company, data={"subject": "C"}, by=None)
    assert (first.number, second.number, other.number) == (1, 2, 1)
    company.settings.ticket_prefix = "HELP"
    company.settings.save()
    second.refresh_from_db()
    assert second.code == "HELP-000002"


def test_ticket_pages(company, owner, agent, features):
    client = logged_in(owner)
    assert client.get(reverse("app:tickets")).status_code == 200
    response = client.post(
        reverse("app:ticket_create"), {"subject": "Printer jam", "priority": "high", "assigned_to": agent.pk}
    )
    ticket = Ticket.objects.get(subject="Printer jam")
    assert response.status_code == 302 and ticket.assigned_to == agent
    detail = client.get(reverse("app:ticket_detail", args=[ticket.public_id]))
    assert detail.status_code == 200 and "TCK-000001" in detail.content.decode()
    rows = client.get(
        reverse("app:tickets"),
        {"draw": 1, "start": 0, "length": 10, "view": "all", "status": "open"},
        headers={"x-requested-with": "XMLHttpRequest"},
    )
    assert rows.json()["recordsFiltered"] == 1
    client.post(
        reverse("app:ticket_update", args=[ticket.public_id]), {"field": "status", "value": "pending"}
    )
    ticket.refresh_from_db()
    assert ticket.status == "pending"
    assert Activity.objects.filter(ticket=ticket, data__event="ticket_status").exists()
    assert client.get(reverse("app:settings_helpdesk")).status_code == 200
    assert client.get(reverse("app:settings_sla_create")).status_code == 200
    assert client.get(reverse("app:settings_category_create")).status_code == 200

    # an agent may take a ticket but not hand it to someone else
    other = Ticket.objects.create(company=company, number=99, subject="Other")
    agent_client = logged_in(agent)
    assert (
        agent_client.post(
            reverse("app:ticket_update", args=[other.public_id]),
            {"field": "assigned_to", "value": owner.public_id},
        ).status_code
        == 403
    )
    agent_client.post(
        reverse("app:ticket_update", args=[other.public_id]),
        {"field": "assigned_to", "value": agent.public_id},
    )
    other.refresh_from_db()
    assert other.assigned_to == agent


def test_sla_policy_form_saves_targets(company, owner, features):
    response = logged_in(owner).post(
        reverse("app:settings_sla_create"),
        {
            "name": "VIP",
            "business_hours_only": "",
            "urgent_first": "15",
            "urgent_resolve": "120",
            "normal_first": "60",
        },
    )
    assert response.status_code == 302
    from apps.tickets.models import SlaPolicy

    policy = SlaPolicy.objects.get(name="VIP")
    assert policy.minutes("urgent", "first") == 15 and policy.minutes("normal", "first") == 60
    assert not policy.business_hours_only


def test_without_helpdesk_in_the_plan_tickets_are_closed_and_hidden(company, owner, plan):
    response = logged_in(owner).get(reverse("app:tickets"))
    assert response.status_code == 403
    home = logged_in(owner).get(reverse("app:dashboard"))
    assert reverse("app:tickets") not in home.content.decode()
    plan.features = {"helpdesk": True}
    plan.save()
    home = logged_in(owner).get(reverse("app:dashboard"))
    assert reverse("app:tickets") in home.content.decode()
