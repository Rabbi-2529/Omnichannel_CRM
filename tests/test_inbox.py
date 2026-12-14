"""The unified inbox (Phase 5): who sees what, actions, auto-assign, notes, pages and live events."""

import datetime as dt

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.channels import services as channel_services
from apps.channels.adapters.base import InboundMessage
from apps.core.presence import get_presence, scope_key
from apps.inbox import services as inbox
from apps.inbox.models import CannedResponse, Conversation, Message
from apps.notifications.models import Notification
from apps.rbac.models import Team

from .conftest import logged_in


@pytest.fixture
def features(plan):
    plan.features = {"website_chat": True, "telegram": True, "sms": True, "email": True, "whatsapp": True}
    plan.max_channels = 10
    plan.save()
    return plan


@pytest.fixture
def telegram(company, owner, features):
    return channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:A"},
        settings={},
        external_id="555",
        by=owner,
    )


def customer_writes(channel, user_id="4242", text="Hello", n=None, name="Jamal"):
    n = n or f"{user_id}:{timezone.now().timestamp()}"
    return inbox.receive(
        channel,
        InboundMessage(
            identity_type="telegram", external_user_id=user_id, name=name, provider_message_id=n, body=text
        ),
    )


# --- visibility -----------------------------------------------------------------------------------
def test_agent_sees_own_and_unassigned_not_colleagues(company, owner, agent, make_user, telegram):
    colleague = make_user(company, "agent")
    free = customer_writes(telegram, "1").conversation
    mine = customer_writes(telegram, "2").conversation
    theirs = customer_writes(telegram, "3").conversation
    inbox.assign(mine, agent, by=owner)
    inbox.assign(theirs, colleague, by=owner)
    visible = set(inbox.visible_conversations(agent, company).values_list("pk", flat=True))
    assert visible == {free.pk, mine.pk}
    client = logged_in(agent)
    assert client.get(reverse("app:inbox_conversation", args=[theirs.public_id])).status_code == 404
    assert client.get(reverse("app:inbox_messages", args=[theirs.public_id])).status_code == 404
    # The owner sees everything.
    assert inbox.visible_conversations(owner, company).count() == 3


def test_team_scoped_unassigned(company, owner, agent, make_user, telegram):
    sales = Team.objects.create(company=company, name="Sales East")
    support = Team.objects.create(company=company, name="Service West")
    sales.members.add(agent)
    for_sales = customer_writes(telegram, "1").conversation
    for_support = customer_writes(telegram, "2").conversation
    inbox.set_team(for_sales, sales, by=owner)
    inbox.set_team(for_support, support, by=owner)
    visible = set(inbox.visible_conversations(agent, company).values_list("pk", flat=True))
    assert for_sales.pk in visible and for_support.pk not in visible


def test_other_company_cannot_reach_a_conversation(company, other_company, telegram):
    conversation = customer_writes(telegram).conversation
    outsider = other_company.users.get(is_owner=True)
    client = logged_in(outsider)
    for name in (
        "app:inbox_conversation",
        "app:inbox_messages",
        "app:inbox_header",
        "app:inbox_side",
        "app:inbox_composer",
    ):
        assert client.get(reverse(name, args=[conversation.public_id])).status_code == 404, name
    assert (
        client.post(reverse("app:inbox_send", args=[conversation.public_id]), {"body": "x"}).status_code
        == 404
    )
    assert (
        client.post(
            reverse("app:inbox_status", args=[conversation.public_id]), {"status": "resolved"}
        ).status_code
        == 404
    )


# --- pages ----------------------------------------------------------------------------------------
def test_inbox_pages_render(company, owner, telegram):
    message = customer_writes(telegram, text="Need help <b>now</b>")
    conversation = message.conversation
    client = logged_in(owner)
    page = client.get(reverse("app:inbox"), {"folder": "unassigned"})
    assert page.status_code == 200
    assert b"Jamal" in page.content and b"inbox-list" in page.content
    opened = client.get(reverse("app:inbox_conversation", args=[conversation.public_id]))
    assert opened.status_code == 200
    assert b"Need help &lt;b&gt;now&lt;/b&gt;" in opened.content  # escaped
    conversation.refresh_from_db()
    assert conversation.unread_count == 0  # opening marks it read
    partial = client.get(
        reverse("app:inbox_conversation", args=[conversation.public_id]),
        HTTP_HX_REQUEST="true",
        HTTP_HX_TARGET="inbox-main",
    )
    assert (
        partial.status_code == 200
        and b"<html" not in partial.content
        and b'id="inbox-main"' in partial.content
    )
    for name in ("app:inbox_header", "app:inbox_side", "app:inbox_composer"):
        assert client.get(reverse(name, args=[conversation.public_id])).status_code == 200, name
    listing = client.get(reverse("app:inbox_list"), {"folder": "unassigned", "q": "Jamal"})
    assert b"Jamal" in listing.content
    counts = client.get(reverse("app:inbox_counts")).json()
    assert counts["unassigned"] == 1 and counts["badge"] == 1


def test_thread_fetches_only_new_messages(company, owner, telegram):
    first = customer_writes(telegram, text="one")
    conversation = first.conversation
    second = customer_writes(telegram, text="two")
    client = logged_in(owner)
    url = reverse("app:inbox_messages", args=[conversation.public_id])
    data = client.get(url, {"after": first.public_id}).json()
    assert "two" in data["html"] and "one" not in data["html"]
    assert data["last"] == str(second.public_id)
    again = client.get(url, {"ids": str(first.public_id)}).json()
    assert "one" in again["html"]
    older = client.get(url, {"before": second.public_id}).json()
    assert "one" in older["html"] and "two" not in older["html"]


def test_send_view_and_duplicate_client_id(
    company, owner, telegram, monkeypatch, django_capture_on_commit_callbacks
):
    sent = []
    from apps.channels.adapters.base import SendResult
    from apps.channels.adapters.telegram import TelegramAdapter

    monkeypatch.setattr(
        TelegramAdapter,
        "send",
        lambda self, message: (
            sent.append(message.body) or SendResult(provider_message_id=f"4242:{len(sent)}")
        ),
    )
    conversation = customer_writes(telegram).conversation
    client = logged_in(owner)
    url = reverse("app:inbox_send", args=[conversation.public_id])
    with django_capture_on_commit_callbacks(execute=True):
        first = client.post(url, {"body": "Hi Jamal", "client_id": "c1"})
        repeat = client.post(url, {"body": "Hi Jamal", "client_id": "c1"})
    assert first.status_code == 200 and repeat.json()["id"] == first.json()["id"]
    assert sent == ["Hi Jamal"]
    conversation.refresh_from_db()
    assert conversation.assigned_to == owner  # answering an unassigned conversation takes it
    assert conversation.first_response_at is not None
    assert client.post(url, {"body": "  "}).status_code == 400


def test_agent_can_take_but_not_assign(company, owner, agent, make_user, telegram):
    colleague = make_user(company, "agent")
    conversation = customer_writes(telegram).conversation
    client = logged_in(agent)
    url = reverse("app:inbox_assign", args=[conversation.public_id])
    assert client.post(url, {"user": colleague.public_id}).status_code == 403
    assert client.post(url, {"user": "me"}).status_code == 200
    conversation.refresh_from_db()
    assert conversation.assigned_to == agent
    assert Notification.objects.filter(user=agent).count() == 0  # taking it yourself: no notification
    owner_client = logged_in(owner)
    owner_client.post(url, {"user": colleague.public_id})
    conversation.refresh_from_db()
    assert conversation.assigned_to == colleague
    assert Notification.objects.filter(user=colleague).exists()


def test_status_snooze_wake_resolve_reopen(company, owner, telegram):
    conversation = customer_writes(telegram).conversation
    client = logged_in(owner)
    url = reverse("app:inbox_status", args=[conversation.public_id])
    assert client.post(url, {"status": "snoozed", "until": "1h"}).status_code == 200
    conversation.refresh_from_db()
    assert conversation.status == "snoozed" and conversation.snoozed_until > timezone.now()
    past = (timezone.localtime() - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert client.post(url, {"status": "snoozed", "until": past}).status_code == 400
    assert inbox.wake_snoozed(now=timezone.now() + dt.timedelta(hours=2)) == 1
    conversation.refresh_from_db()
    assert conversation.status == "open"
    client.post(url, {"status": "resolved"})
    conversation.refresh_from_db()
    assert conversation.status == "resolved" and conversation.resolved_at
    # The customer writes again soon after: the same conversation opens again.
    again = customer_writes(telegram, text="one more thing")
    assert again.conversation_id == conversation.pk
    conversation.refresh_from_db()
    assert conversation.status == "open"


def test_customer_writing_long_after_resolve_starts_new_conversation(company, owner, telegram):
    conversation = customer_writes(telegram).conversation
    inbox.set_status(conversation, "resolved", by=owner)
    Conversation.objects.filter(pk=conversation.pk).update(resolved_at=timezone.now() - dt.timedelta(days=30))
    later = customer_writes(telegram, text="new question")
    assert later.conversation_id != conversation.pk


def test_note_with_mention_notifies_and_stays_internal(company, owner, agent, telegram):
    conversation = customer_writes(telegram).conversation
    client = logged_in(owner)
    response = client.post(
        reverse("app:inbox_note", args=[conversation.public_id]),
        {"body": f"@{agent.full_name} please check the invoice", "mentions": [agent.public_id]},
    )
    assert response.status_code == 200
    note = Message.objects.get(public_id=response.json()["id"])
    assert note.kind == "note" and note.status == "sent"
    assert Notification.objects.filter(user=agent, kind="mention").exists()


def test_mention_not_in_text_is_ignored(company, owner, agent, telegram):
    conversation = customer_writes(telegram).conversation
    logged_in(owner).post(
        reverse("app:inbox_note", args=[conversation.public_id]),
        {"body": "no names here", "mentions": [agent.public_id]},
    )
    assert not Notification.objects.filter(user=agent, kind="mention").exists()


def test_canned_replies_shortcut_and_privacy(company, owner, agent):
    client = logged_in(agent)
    response = client.post(
        reverse("app:settings_canned_create"),
        {"shortcut": "/Price List", "title": "Prices", "body": "Our prices…", "is_shared": "on"},
    )
    assert response.status_code == 302, response.context["form"].errors
    mine = CannedResponse.objects.get(company=company)
    assert mine.shortcut == "price-list"
    assert mine.is_shared is False  # agents cannot share with everyone
    other_agent_client = logged_in(owner)
    assert other_agent_client.get(reverse("app:settings_canned")).status_code == 200


# --- auto-assign ----------------------------------------------------------------------------------
def online(user):
    get_presence().touch(scope_key(user.company_id), user.pk, f"conn-{user.pk}")


@pytest.fixture
def two_agents(company, make_user):
    cache.clear()
    first, second = make_user(company, "agent"), make_user(company, "agent")
    return first, second


def set_mode(company, mode, **extra):
    company.settings.auto_assign_mode = mode
    for key, value in extra.items():
        setattr(company.settings, key, value)
    company.settings.save()


def test_round_robin_only_online(company, owner, telegram, two_agents):
    first, second = two_agents
    set_mode(company, "round_robin", auto_assign_sticky=False)
    assert customer_writes(telegram, "1").conversation.assigned_to is None  # nobody online
    online(first)
    online(second)
    a = Conversation.objects.get(pk=customer_writes(telegram, "2").conversation_id).assigned_to
    b = Conversation.objects.get(pk=customer_writes(telegram, "3").conversation_id).assigned_to
    assert {a, b} == {first, second}


def test_least_busy_and_capacity(company, owner, telegram, two_agents):
    first, second = two_agents
    set_mode(company, "least_busy", auto_assign_sticky=False)
    online(first)
    online(second)
    busy = customer_writes(telegram, "1").conversation
    inbox.assign(busy, first, by=owner)
    chosen = Conversation.objects.get(pk=customer_writes(telegram, "2").conversation_id).assigned_to
    assert chosen == second
    second.max_open_chats = 1
    second.save()
    first.max_open_chats = 1
    first.save()
    assert Conversation.objects.get(pk=customer_writes(telegram, "3").conversation_id).assigned_to is None


def test_away_agents_get_nothing(company, owner, telegram, two_agents):
    first, second = two_agents
    set_mode(company, "round_robin", auto_assign_sticky=False)
    online(first)
    first.availability = "away"
    first.save()
    assert Conversation.objects.get(pk=customer_writes(telegram, "1").conversation_id).assigned_to is None


def test_sticky_gives_returning_customer_the_same_agent(company, owner, telegram, two_agents):
    first, second = two_agents
    set_mode(company, "round_robin", auto_assign_sticky=True)
    online(first)
    online(second)
    conversation = customer_writes(telegram, "1").conversation
    conversation.refresh_from_db()
    who = conversation.assigned_to
    inbox.set_status(conversation, "resolved", by=owner)
    Conversation.objects.filter(pk=conversation.pk).update(resolved_at=timezone.now() - dt.timedelta(days=30))
    later = Conversation.objects.get(pk=customer_writes(telegram, "1", text="back").conversation_id)
    assert later.pk != conversation.pk and later.assigned_to == who


def test_manual_mode_assigns_nobody(company, telegram, two_agents):
    for agent in two_agents:
        online(agent)
    set_mode(company, "manual")
    assert Conversation.objects.get(pk=customer_writes(telegram).conversation_id).assigned_to is None


def test_away_message_outside_business_hours(
    company, owner, telegram, monkeypatch, django_capture_on_commit_callbacks
):
    company.settings.away_message = "We are closed, back at 9."
    company.settings.business_hours = {}
    company.settings.save()
    from apps.channels.adapters.base import SendResult
    from apps.channels.adapters.telegram import TelegramAdapter

    monkeypatch.setattr(
        TelegramAdapter, "send", lambda self, message: SendResult(provider_message_id=f"away:{message.pk}")
    )
    with django_capture_on_commit_callbacks(execute=True):
        conversation = customer_writes(telegram).conversation
        customer_writes(telegram, text="hello?")
    bot = Message.objects.filter(conversation=conversation, sender_type="bot")
    assert bot.count() == 1  # once, not for every message
    assert bot.get().body == "We are closed, back at 9."


# --- dashboard ------------------------------------------------------------------------------------
def test_inbox_stats(company, owner, telegram):
    conversation = customer_writes(telegram).conversation
    customer_writes(telegram, "2")
    inbox.assign(conversation, owner, by=owner)
    inbox.set_status(conversation, "resolved", by=owner)
    stats = inbox.inbox_stats(company, owner)
    assert stats["open"] == 1 and stats["unassigned"] == 1 and stats["resolved_today"] == 1


def test_deactivating_an_agent_hands_their_conversations_back(company, owner, agent, telegram):
    from apps.company_admin.services import deactivate_company_user

    conversation = customer_writes(telegram).conversation
    inbox.assign(conversation, agent, by=owner)
    moved = deactivate_company_user(agent, by=owner)
    conversation.refresh_from_db()
    assert conversation.assigned_to is None and moved["conversations"] == 1


def test_contact_page_lists_conversations_and_can_start_one(company, owner, telegram):
    conversation = customer_writes(telegram, text="from the contact page").conversation
    url = reverse("app:contact_detail", args=[conversation.contact.public_id])
    page = logged_in(owner).get(url)
    assert page.status_code == 200
    assert b"from the contact page" in page.content
    # Telegram cannot write first (the customer must start); with an SMS channel the button appears.
    assert b'id="new-conversation"' not in page.content
    channel_services.create_channel(
        company,
        channel_type="sms",
        name="SMS",
        credentials={"api_url": "https://sms.test/api"},
        settings={},
        by=owner,
    )
    assert b'id="new-conversation"' in logged_in(owner).get(url).content


def test_dashboard_shows_inbox_numbers(company, owner, telegram):
    customer_writes(telegram)
    page = logged_in(owner).get(reverse("app:dashboard"))
    assert page.status_code == 200 and b'id="co-inbox"' in page.content


def test_a_reply_stuck_in_sending_is_shown_as_not_sent(company, owner, telegram):
    conversation = customer_writes(telegram, text="hello").conversation
    old = inbox.send_message(conversation, user=owner, body="never left")  # no worker ran it
    fresh = inbox.send_message(conversation, user=owner, body="just now")
    Message.objects.filter(pk=old.pk).update(updated_at=timezone.now() - dt.timedelta(minutes=20))
    assert inbox.fail_stuck_messages() == 1
    old.refresh_from_db()
    fresh.refresh_from_db()
    assert old.status == "failed" and old.error
    assert fresh.status == "queued"


# --- Alerts at scale (Phase 12 load test) ----------------------------------------------------------
def test_users_who_see_matches_the_visibility_rules(company, owner, make_user, telegram):
    """users_who_see decides in Python (three queries, whatever the team size); it must give
    exactly the people the per-user visibility filter gives, in every combination."""
    import itertools

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    sales = Team.objects.create(company=company, name="Sales North")
    support = Team.objects.create(company=company, name="Support South")
    people = []
    for role in ("agent", "manager", "admin"):
        for teams in ((), (sales,), (sales, support)):
            user = make_user(company, role)
            user.teams.set(teams)
            people.append(user)
    people.append(make_user(company, "agent", status="inactive"))
    conversation = customer_writes(telegram, "77").conversation
    for assignee, team in itertools.product([None, owner, *people[:4]], [None, sales, support]):
        Conversation.objects.filter(pk=conversation.pk).update(assigned_to=assignee, team=team)
        conversation.refresh_from_db()
        everyone = inbox.users_with_perm(company.pk, "inbox.view_assigned")
        expected = sorted(u.pk for u in everyone if inbox.can_see(u, conversation))
        with CaptureQueriesContext(connection) as queries:
            got = sorted(inbox.users_who_see(conversation))
        assert got == expected, (assignee, team)
        assert len(queries) <= 3
