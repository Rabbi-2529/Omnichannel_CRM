"""Automation (Phase 8): rules (trigger -> conditions -> actions), signed webhooks, welcome and away
replies, keyword routing, idle conversations and the menu bot.

Every outside call (Telegram, the webhook receiver) is mocked with httpx.MockTransport.
"""

import datetime as dt
import hashlib
import hmac
import json
import socket

import httpx
import pytest
from django.urls import reverse
from django.utils import timezone

from apps.automation import engine
from apps.automation.models import AutomationLog, AutomationRule, MenuBot
from apps.automation.tasks import auto_resolve_idle, run_idle_rules
from apps.channels import http as channel_http
from apps.channels import services as channel_services
from apps.channels.adapters.base import InboundMessage
from apps.crm.models import Contact, Tag
from apps.inbox import services as inbox
from apps.inbox.models import Conversation, ConversationEvent, Message
from apps.notifications.models import Notification
from apps.rbac.models import Team
from apps.sales import services as sales
from apps.tickets.models import Ticket

from .conftest import logged_in


@pytest.fixture
def features(plan):
    plan.features = {"automation": True, "helpdesk": True, "sales": True, "telegram": True}
    plan.max_channels = 10
    plan.save()
    return plan


@pytest.fixture
def outside():
    """Every HTTP call answers 200 and is recorded (Telegram sends, webhook receivers)."""
    calls = []

    def handler(request):
        calls.append(request)
        if "api.telegram.org" in str(request.url):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": len(calls)}})
        return httpx.Response(200, json={"ok": True})

    channel_http.transport = httpx.MockTransport(handler)
    yield calls
    channel_http.transport = None


@pytest.fixture
def telegram(company, owner, features):
    return channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:A"},
        settings={},
        external_id="tg-auto",
        by=owner,
    )


@pytest.fixture
def always_open(company):
    company.settings.business_hours = {
        d: [["00:00", "24:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    }
    company.settings.save()
    return company


def writes(channel, text, user_id="21", n=[0]):  # noqa: B006 - a counter shared by the calls
    n[0] += 1
    return inbox.receive(
        channel,
        InboundMessage(
            identity_type="telegram",
            external_user_id=user_id,
            name="Jamal",
            provider_message_id=f"{user_id}:{n[0]}",
            body=text,
        ),
    )


def rule(company, trigger="message_received", conditions=(), actions=(), **values):
    return AutomationRule.objects.create(
        company=company,
        name=values.pop("name", "Rule"),
        trigger=trigger,
        conditions=list(conditions),
        actions=list(actions),
        **values,
    )


def bot_texts(conversation):
    return list(conversation.messages.filter(sender_type="bot").order_by("id").values_list("body", flat=True))


# --- Rules ------------------------------------------------------------------------------------------------
def test_keyword_routing_tags_sends_to_team_and_replies(company, owner, agent, telegram, always_open):
    sales_team = Team.objects.create(company=company, name="Sales")
    sales_team.members.add(agent)
    price = Tag.objects.create(company=company, name="price")
    rule(
        company,
        name="Price questions",
        conditions=[{"field": "message_text", "op": "any_word", "value": "price, cost, how much"}],
        actions=[
            {"type": "assign_team", "team": str(sales_team.public_id)},
            {"type": "tag_conversation", "tag": str(price.public_id)},
            {"type": "reply", "text": "Hi {first_name}, Sales will answer soon."},
        ],
    )
    message = writes(telegram, "What is the PRICE of the blue one?")
    conversation = Conversation.objects.get(pk=message.conversation_id)
    assert conversation.team == sales_team
    assert list(conversation.tags.all()) == [price]
    assert "Hi Jamal, Sales will answer soon." in bot_texts(conversation)
    log = AutomationLog.objects.get()
    assert log.result == "done" and [d["type"] for d in log.detail] == [
        "assign_team",
        "tag_conversation",
        "reply",
    ]
    assert AutomationRule.objects.get().run_count == 1

    other = writes(telegram, "Hello there", user_id="22")
    assert Conversation.objects.get(pk=other.conversation_id).team is None


def test_match_any_and_stop_after(company, owner, telegram, always_open):
    vip = Tag.objects.create(company=company, name="vip")
    rule(
        company,
        name="First",
        match="any",
        stop_after=True,
        sort_order=0,
        conditions=[
            {"field": "message_text", "op": "contains", "value": "urgent"},
            {"field": "channel_type", "op": "is", "value": "telegram"},
        ],
        actions=[{"type": "set_priority", "priority": "urgent"}],
    )
    rule(
        company,
        name="Second",
        sort_order=1,
        actions=[{"type": "tag_conversation", "tag": str(vip.public_id)}],
    )
    conversation = Conversation.objects.get(pk=writes(telegram, "hi").conversation_id)
    assert conversation.priority == "urgent"  # any: the channel matched
    assert not conversation.tags.exists()  # the first rule stopped the rest
    assert list(AutomationLog.objects.values_list("rule__name", flat=True)) == ["First"]


def test_outside_hours_condition(company, owner, telegram, always_open):
    rule(
        company,
        conditions=[{"field": "business_hours", "op": "is", "value": "closed"}],
        actions=[{"type": "set_priority", "priority": "high"}],
    )
    conversation = Conversation.objects.get(pk=writes(telegram, "hi").conversation_id)
    assert conversation.priority == "normal"  # open now: the "after hours" rule does not run

    company.settings.business_hours = {}  # every day closed
    company.settings.save()
    late = Conversation.objects.get(pk=writes(telegram, "hi", user_id="25").conversation_id)
    assert late.priority == "high"


def test_new_conversation_rule_creates_a_ticket_and_ticket_rule_notifies(
    company, owner, agent, telegram, always_open
):
    rule(
        company,
        trigger="conversation_created",
        actions=[{"type": "create_ticket", "category": "", "priority": "high"}],
    )
    rule(
        company,
        trigger="ticket_created",
        actions=[{"type": "notify", "who": str(agent.public_id), "text": "New ticket!"}],
    )
    conversation = Conversation.objects.get(pk=writes(telegram, "My order did not arrive").conversation_id)
    ticket = Ticket.objects.get(conversation=conversation)
    assert ticket.source == "automation" and ticket.priority == "high"
    assert Notification.objects.filter(user=agent, title="New ticket!").exists()
    # the second message does not create a second ticket
    writes(telegram, "Hello?")
    assert Ticket.objects.count() == 1


def test_contact_created_rule_tags_the_contact(company, owner, features):
    lead = Tag.objects.create(company=company, name="new lead")
    rule(company, trigger="contact_created", actions=[{"type": "tag_contact", "tag": str(lead.public_id)}])
    logged_in(owner).post(
        reverse("app:contact_create"),
        {"full_name": "Nila", "mobile": "01711000009", "lifecycle_stage": "lead"},
    )
    assert list(Contact.objects.get(full_name="Nila").tags.all()) == [lead]


def test_deal_stage_rule_calls_a_signed_webhook(
    company, owner, features, outside, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, port, *a, **k: [(2, 1, 6, "", ("93.184.216.34", port))]
    )
    deal = sales.create_deal(company, data={"title": "Big one", "value": 5000}, by=owner)
    won = deal.pipeline.stages.get(kind="won")
    hook = rule(
        company,
        trigger="deal_stage_changed",
        conditions=[
            {"field": "deal_stage", "op": "is", "value": str(won.public_id)},
            {"field": "deal_value", "op": "gte", "value": "1000"},
        ],
        actions=[{"type": "webhook", "url": "https://hooks.example.com/crm"}],
    )
    with django_capture_on_commit_callbacks(execute=True):
        sales.move_deal(deal, deal.pipeline.stages.get(name="Qualified"), by=owner)
    assert not outside  # the condition does not match yet
    with django_capture_on_commit_callbacks(execute=True):
        sales.move_deal(deal, won, by=owner)
    (request,) = outside
    assert str(request.url) == "https://hooks.example.com/crm"
    body = request.content
    expected = "sha256=" + hmac.new(hook.secret.encode(), body, hashlib.sha256).hexdigest()
    assert request.headers["X-Signature"] == expected
    payload = json.loads(body)
    assert payload["event"] == "deal_stage_changed" and payload["data"]["deal"]["stage"] == "Won"


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1"])
def test_webhooks_to_private_addresses_are_refused(address, monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port, *a, **k: [(2, 1, 6, "", (address, port))])
    with pytest.raises(engine.WebhookRefused):
        engine.check_webhook_url("https://inside.example.com/hook")
    with pytest.raises(engine.WebhookRefused):
        engine.check_webhook_url("ftp://example.com/x")


def test_a_rule_cannot_set_off_rules_without_end(company, owner, telegram, always_open):
    # "conversation created" creates a ticket; "ticket created" rules run; deeper chains stop.
    rule(company, trigger="conversation_created", actions=[{"type": "create_ticket"}])
    rule(company, trigger="ticket_created", actions=[{"type": "set_priority", "priority": "urgent"}])
    writes(telegram, "hi")
    assert AutomationLog.objects.count() == 2
    assert Ticket.objects.get().priority == "urgent"


def test_no_rules_without_the_plan_feature(company, owner, telegram, plan, always_open):
    rule(company, actions=[{"type": "set_priority", "priority": "urgent"}])
    plan.features = {"telegram": True}
    plan.save()
    conversation = Conversation.objects.get(pk=writes(telegram, "hi").conversation_id)
    assert conversation.priority == "normal" and not AutomationLog.objects.exists()


# --- Idle conversations ----------------------------------------------------------------------------------
def test_quiet_conversation_rule_runs_once_per_quiet_spell(company, owner, agent, telegram, always_open):
    rule(
        company,
        trigger="conversation_idle",
        idle_minutes=30,
        conditions=[{"field": "last_message_from", "op": "is", "value": "customer"}],
        actions=[{"type": "notify", "who": "managers", "text": "Customer waiting 30 min"}],
    )
    conversation = Conversation.objects.get(pk=writes(telegram, "hello?").conversation_id)
    assert run_idle_rules() == 0  # not quiet long enough
    Conversation.objects.filter(pk=conversation.pk).update(
        last_message_at=timezone.now() - dt.timedelta(minutes=31)
    )
    assert run_idle_rules() == 1
    assert run_idle_rules() == 0  # once per quiet spell
    assert Notification.objects.filter(user=owner, title="Customer waiting 30 min").count() == 1


def test_auto_resolve_when_the_customer_stopped_answering(company, owner, agent, telegram, features):
    company.settings.idle_resolve_hours = 2
    company.settings.save()
    conversation = Conversation.objects.get(pk=writes(telegram, "hi").conversation_id)
    inbox.send_message(conversation, user=agent, body="Anything else?")
    assert auto_resolve_idle() == 0
    Conversation.objects.filter(pk=conversation.pk).update(
        last_message_at=timezone.now() - dt.timedelta(hours=3)
    )
    assert auto_resolve_idle() == 1
    conversation.refresh_from_db()
    assert conversation.status == "resolved"
    assert conversation.events.filter(kind=ConversationEvent.Kind.AUTOMATION).exists()
    # the customer's own last message is never closed this way
    waiting = Conversation.objects.get(pk=writes(telegram, "still there?", user_id="23").conversation_id)
    Conversation.objects.filter(pk=waiting.pk).update(last_message_at=timezone.now() - dt.timedelta(hours=3))
    assert auto_resolve_idle() == 0


# --- Welcome, away, menu bot -------------------------------------------------------------------------------
def test_welcome_in_hours_and_away_after_hours(company, owner, telegram, always_open):
    company.settings.welcome_message = "Welcome! An agent will reply soon."
    company.settings.away_message = "We are closed now."
    company.settings.save()
    conversation = Conversation.objects.get(pk=writes(telegram, "hi").conversation_id)
    assert bot_texts(conversation) == ["Welcome! An agent will reply soon."]
    writes(telegram, "hello again")  # not a new conversation: no second welcome
    assert bot_texts(conversation) == ["Welcome! An agent will reply soon."]

    company.settings.business_hours = {"mon": [["09:00", "09:01"]]}
    company.settings.save()
    late = Conversation.objects.get(pk=writes(telegram, "hi", user_id="24").conversation_id)
    assert bot_texts(late) == ["We are closed now."]


def test_menu_bot_sends_the_customer_to_the_chosen_team(company, owner, agent, telegram, features):
    support, _created = Team.objects.get_or_create(company=company, name="Support")
    support.members.add(agent)
    MenuBot.objects.create(
        company=company,
        is_active=True,
        greeting="Hello! What do you need?",
        options=[
            {"key": "1", "label": "Sales", "team": ""},
            {"key": "2", "label": "Support", "team": str(support.public_id)},
        ],
        invalid_reply="Please answer with a number.",
        after_choice="Thanks, {option} will help you.",
    )
    conversation = Conversation.objects.get(pk=writes(telegram, "hi").conversation_id)
    assert bot_texts(conversation) == ["Hello! What do you need?\n1 - Sales\n2 - Support"]
    assert conversation.bot_state == "menu" and conversation.assigned_to is None  # nobody until they choose

    writes(telegram, "pizza")
    conversation.refresh_from_db()
    assert conversation.bot_state == "menu2"
    assert bot_texts(conversation)[-1].startswith("Please answer with a number.")

    writes(telegram, "2")
    conversation.refresh_from_db()
    assert conversation.bot_state == "" and conversation.team == support
    assert bot_texts(conversation)[-1] == "Thanks, Support will help you."
    assert conversation.events.filter(kind=ConversationEvent.Kind.AUTOMATION, data__menu="Support").exists()


def test_menu_bot_steps_aside_after_two_wrong_answers(company, owner, telegram, features):
    MenuBot.objects.create(
        company=company, is_active=True, options=[{"key": "1", "label": "Sales", "team": ""}]
    )
    conversation = Conversation.objects.get(pk=writes(telegram, "hi", user_id="31").conversation_id)
    writes(telegram, "x", user_id="31")
    writes(telegram, "y", user_id="31")
    conversation.refresh_from_db()
    assert conversation.bot_state == ""
    assert Message.objects.filter(conversation=conversation, sender_type="bot").count() == 2


# --- Pages: the rule builder checks everything on the server ----------------------------------------------
def test_rule_builder_saves_and_refuses_bad_rules(company, owner, features, monkeypatch):
    team = Team.objects.create(company=company, name="Billing")
    client = logged_in(owner)
    assert client.get(reverse("app:automation")).status_code == 200
    assert client.get(reverse("app:automation_rule_create")).status_code == 200
    good = {
        "name": "Bills to Billing",
        "trigger": "message_received",
        "match": "all",
        "idle_minutes": 60,
        "is_active": "on",
        "conditions_json": json.dumps([{"field": "message_text", "op": "contains", "value": "invoice"}]),
        "actions_json": json.dumps([{"type": "assign_team", "team": str(team.public_id)}]),
    }
    assert client.post(reverse("app:automation_rule_create"), good).status_code == 302
    saved = AutomationRule.objects.get(name="Bills to Billing")
    assert saved.actions == [{"type": "assign_team", "team": str(team.public_id)}]
    assert client.get(reverse("app:automation_rule", args=[saved.public_id])).status_code == 200

    bad_cases = [
        # a condition that does not belong to this trigger
        {"conditions_json": json.dumps([{"field": "deal_value", "op": "gte", "value": "5"}])},
        # a team of another company / made up
        {
            "actions_json": json.dumps(
                [{"type": "assign_team", "team": "00000000-0000-0000-0000-000000000000"}]
            )
        },
        # an action that does not exist
        {"actions_json": json.dumps([{"type": "delete_everything"}])},
        # no action at all
        {"actions_json": "[]"},
        # a webhook into the server's own network
        {"actions_json": json.dumps([{"type": "webhook", "url": "http://127.0.0.1:8000/admin"}])},
    ]
    for change in bad_cases:
        response = client.post(reverse("app:automation_rule_create"), {**good, "name": "Bad", **change})
        assert response.status_code == 200, change
    assert not AutomationRule.objects.filter(name="Bad").exists()

    assert client.get(reverse("app:automation_log")).status_code == 200
    assert client.get(reverse("app:automation_menu_bot")).status_code == 200
    response = client.post(
        reverse("app:automation_menu_bot"),
        {
            "is_active": "on",
            "greeting": "Hi",
            "invalid_reply": "",
            "after_choice": "",
            "options_json": json.dumps([{"key": "1", "label": "Billing", "team": str(team.public_id)}]),
        },
    )
    assert response.status_code == 302
    assert MenuBot.objects.get(company=company).options == [
        {"key": "1", "label": "Billing", "team": str(team.public_id)}
    ]


def test_agents_cannot_manage_automation(company, agent, features):
    assert logged_in(agent).get(reverse("app:automation")).status_code == 403
