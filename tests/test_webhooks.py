"""Outgoing webhooks (Phase 11): events, signature, retries, turning off, the address guard, settings.

Every request goes to httpx.MockTransport (apps.channels.http.transport): nothing leaves the test.
"""

import datetime as dt
import json
import socket

import httpx
import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.api import outbound, webhooks
from apps.api.catalog import EVENTS
from apps.api.models import WebhookDelivery, WebhookEndpoint
from apps.api.tasks import purge_webhook_deliveries, retry_webhooks
from apps.channels import http as channel_http
from apps.channels import services as channel_services
from apps.channels.adapters.base import InboundMessage
from apps.companies.models import FEATURES
from apps.core.models import AuditLog
from apps.crm import services as crm
from apps.inbox import services as inbox
from apps.notifications.models import Notification
from apps.sales import services as sales
from apps.tickets import services as tickets

from .conftest import logged_in


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()
    yield
    cache.clear()
    channel_http.transport = None


@pytest.fixture
def full_plan(plan):
    plan.features = dict.fromkeys(FEATURES, True)
    plan.max_channels = 10
    plan.save()
    return plan


@pytest.fixture
def private_ok(settings):
    settings.AUTOMATION_ALLOW_PRIVATE_WEBHOOKS = True  # http://hooks.test/ without a DNS lookup


@pytest.fixture
def receiver():
    """A fake receiver: records requests and answers with `state["status"]`."""
    state = {"status": 200, "calls": []}

    def handle(request):
        state["calls"].append(request)
        if request.url.host == "sms.test":
            return httpx.Response(200, json={"code": "445000", "campaign_id": "C-9"})
        if state["status"] == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if state["status"] == "refused":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(state["status"], json={"ok": state["status"] == 200})

    channel_http.transport = httpx.MockTransport(handle)
    return state


def hooks(state):
    return [r for r in state["calls"] if r.url.host != "sms.test"]


def make_endpoint(company, events, url="http://hooks.test/crm"):
    endpoint = WebhookEndpoint.objects.create(company=company, url=url, events=events)
    webhooks.endpoints_changed(company.pk)
    return endpoint


# --- Delivery and signature -----------------------------------------------------------------------
def test_contact_created_is_delivered_signed(
    company, owner, full_plan, private_ok, receiver, django_capture_on_commit_callbacks
):
    endpoint = make_endpoint(company, ["contact.created"])
    with django_capture_on_commit_callbacks(execute=True):
        contact = crm.create_contact(
            company, data={"full_name": "Rahim", "mobile": "+8801711000000"}, by=owner
        )
    [request] = hooks(receiver)
    body = request.content
    assert request.headers["X-Webhook-Event"] == "contact.created"
    assert request.headers["Content-Type"] == "application/json"
    assert webhooks.verify(endpoint.secret, request.headers["X-Webhook-Signature"], body)
    assert not webhooks.verify("whsec_other", request.headers["X-Webhook-Signature"], body)
    assert not webhooks.verify(endpoint.secret, request.headers["X-Webhook-Signature"], body + b" ")
    payload = json.loads(body)
    assert payload["event"] == "contact.created" and payload["id"] == request.headers["X-Webhook-Id"]
    assert payload["data"]["contact"]["id"] == str(contact.public_id)
    assert payload["data"]["contact"]["mobile"] == "+8801711000000"

    delivery = WebhookDelivery.objects.get()
    assert delivery.status == "succeeded" and delivery.attempts == 1 and delivery.response_code == 200
    endpoint.refresh_from_db()
    assert endpoint.last_success_at is not None and endpoint.failure_streak == 0


def test_old_signatures_are_refused():
    body = b'{"x":1}'
    old = webhooks.signature("whsec_s", 1_000_000, body)
    assert webhooks.verify("whsec_s", old, body, now=1_000_100)
    assert not webhooks.verify("whsec_s", old, body, now=1_000_000 + 301)
    assert not webhooks.verify("whsec_s", "garbage", body)


def test_only_subscribed_events_and_only_with_the_feature(
    company, owner, full_plan, private_ok, receiver, django_capture_on_commit_callbacks
):
    make_endpoint(company, ["deal.won"])
    with django_capture_on_commit_callbacks(execute=True):
        crm.create_contact(company, data={"full_name": "Nobody listens"}, by=owner)
    assert not WebhookDelivery.objects.exists()

    make_endpoint(company, ["contact.created"])
    full_plan.features = {**full_plan.features, "api": False}
    full_plan.save()
    with django_capture_on_commit_callbacks(execute=True):
        crm.create_contact(company, data={"full_name": "No plan"}, by=owner)
    assert not WebhookDelivery.objects.exists() and not hooks(receiver)


def test_nothing_is_sent_for_a_rolled_back_change(company, owner, full_plan, private_ok, receiver):
    from django.db import transaction

    make_endpoint(company, ["contact.created"])
    with pytest.raises(RuntimeError), transaction.atomic():
        crm.create_contact(company, data={"full_name": "Undone"}, by=owner)
        raise RuntimeError
    assert not WebhookDelivery.objects.exists()


def test_inbox_deal_and_ticket_events(
    company, owner, full_plan, private_ok, receiver, django_capture_on_commit_callbacks
):
    make_endpoint(company, list(EVENTS))
    channel = channel_services.create_channel(
        company,
        channel_type="sms",
        name="SMS",
        credentials={"api_url": "https://sms.test/api", "api_key": "k", "sender_id": "1"},
        settings={},
        external_id="",
        by=owner,
    )
    with django_capture_on_commit_callbacks(execute=True):
        message = inbox.receive(
            channel,
            InboundMessage(
                identity_type="sms",
                external_user_id="8801711000000",
                phone="+8801711000000",
                provider_message_id="in-1",
                body="Hello",
            ),
        )
    conversation = message.conversation
    with django_capture_on_commit_callbacks(execute=True):
        inbox.assign(conversation, owner, by=owner)
        inbox.send_message(conversation, user=owner, body="Hi!")
        inbox.set_status(conversation, "resolved", by=owner, survey=False)
    with django_capture_on_commit_callbacks(execute=True):
        deal = sales.create_deal(company, data={"title": "Order", "contact": conversation.contact}, by=owner)
        sales.close_deal(deal, "won", by=owner)
        ticket = tickets.create_ticket(company, data={"subject": "Help"}, by=owner)
        tickets.set_status(ticket, "resolved", by=owner)
    events = [r.headers["X-Webhook-Event"] for r in hooks(receiver)]
    for wanted in (
        "conversation.created",
        "message.received",
        "conversation.assigned",
        "message.sent",
        "message.status_changed",
        "conversation.status_changed",
        "deal.created",
        "deal.stage_changed",
        "deal.won",
        "ticket.created",
        "ticket.status_changed",
    ):
        assert wanted in events, (wanted, events)
    received = next(
        json.loads(r.content) for r in hooks(receiver) if r.headers["X-Webhook-Event"] == "message.received"
    )
    assert (
        received["data"]["message"]["text"] == "Hello" and received["data"]["message"]["sender"] == "contact"
    )
    won = next(json.loads(r.content) for r in hooks(receiver) if r.headers["X-Webhook-Event"] == "deal.won")
    assert won["data"]["deal"]["status"] == "won"


# --- Retries and turning off ----------------------------------------------------------------------
def test_failures_are_tried_again_with_growing_delays_then_fail(
    company, owner, full_plan, private_ok, receiver, django_capture_on_commit_callbacks
):
    receiver["status"] = 500
    endpoint = make_endpoint(company, ["contact.created"])
    with django_capture_on_commit_callbacks(execute=True):
        crm.create_contact(company, data={"full_name": "Rahim"}, by=owner)
    delivery = WebhookDelivery.objects.get()
    assert delivery.status == "retrying" and delivery.attempts == 1
    assert delivery.error == "The endpoint answered 500."
    first_wait = delivery.next_retry_at - delivery.last_attempt_at
    assert dt.timedelta(seconds=55) < first_wait < dt.timedelta(seconds=65)

    assert retry_webhooks() == 0  # not due yet
    delays = []
    for _n in range(webhooks.MAX_ATTEMPTS - 1):
        WebhookDelivery.objects.filter(pk=delivery.pk).update(next_retry_at=timezone.now())
        with django_capture_on_commit_callbacks(execute=True):
            assert retry_webhooks() == 1
        delivery.refresh_from_db()
        if delivery.next_retry_at:
            delays.append(round((delivery.next_retry_at - delivery.last_attempt_at).total_seconds()))
    assert delivery.status == "failed" and delivery.attempts == webhooks.MAX_ATTEMPTS
    assert delays == list(webhooks.RETRY_DELAYS[1:])  # growing: 5 min, 30 min, 2 h, 6 h, 12 h
    assert len(hooks(receiver)) == webhooks.MAX_ATTEMPTS
    attempts = [r.headers["X-Webhook-Attempt"] for r in hooks(receiver)]
    assert attempts == [str(n) for n in range(1, webhooks.MAX_ATTEMPTS + 1)]
    assert len({r.headers["X-Webhook-Id"] for r in hooks(receiver)}) == 1  # one event id throughout
    endpoint.refresh_from_db()
    assert endpoint.failure_streak == 1 and endpoint.is_active


def test_a_refused_test_event_fails_once_with_a_plain_reason(
    company, owner, full_plan, private_ok, receiver, django_capture_on_commit_callbacks
):
    receiver["status"] = "refused"
    endpoint = make_endpoint(company, ["contact.created"])
    with django_capture_on_commit_callbacks(execute=True):
        webhooks.send_test(endpoint, by=owner)
    delivery = WebhookDelivery.objects.get()
    assert delivery.status == "failed" and delivery.attempts == 1  # a test is tried once
    assert delivery.error == "Could not connect: nothing answered at this address, or it refused us."
    endpoint.refresh_from_db()
    assert endpoint.failure_streak == 0  # tests do not count toward turning it off


def test_an_endpoint_that_keeps_failing_is_turned_off_and_admins_told(
    company, owner, full_plan, private_ok, receiver, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(webhooks, "MAX_ATTEMPTS", 1)
    monkeypatch.setattr(webhooks, "FAILURES_TO_DISABLE", 2)
    receiver["status"] = "timeout"
    endpoint = make_endpoint(company, ["contact.created"])
    for name in ("One", "Two"):
        with django_capture_on_commit_callbacks(execute=True):
            crm.create_contact(company, data={"full_name": name}, by=owner)
    assert WebhookDelivery.objects.filter(status="failed").count() == 2
    assert WebhookDelivery.objects.first().error == "No answer in 10 seconds."
    endpoint.refresh_from_db()
    assert not endpoint.is_active and "2 failed deliveries" in endpoint.disabled_reason
    assert Notification.objects.filter(user=owner, kind="webhook").exists()
    assert AuditLog.objects.filter(action="webhook.disabled").exists()
    # Nothing more is sent to it.
    with django_capture_on_commit_callbacks(execute=True):
        crm.create_contact(company, data={"full_name": "Three"}, by=owner)
    assert WebhookDelivery.objects.count() == 2


def test_stuck_and_orphaned_retries_are_cleaned_up(company, full_plan, private_ok):
    endpoint = make_endpoint(company, ["contact.created"])
    stuck = WebhookDelivery.objects.create(
        company=company,
        endpoint=endpoint,
        event="contact.created",
        status="sending",
        last_attempt_at=timezone.now() - dt.timedelta(minutes=10),
    )
    assert webhooks.due_deliveries() == [stuck.pk]
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(is_active=False)
    assert webhooks.due_deliveries() == []
    stuck.refresh_from_db()
    assert stuck.status == "failed" and stuck.error == "The endpoint is turned off."


def test_old_finished_deliveries_are_purged(company, full_plan):
    endpoint = make_endpoint(company, ["contact.created"])
    old = WebhookDelivery.objects.create(company=company, endpoint=endpoint, event="x", status="succeeded")
    WebhookDelivery.objects.filter(pk=old.pk).update(created_at=timezone.now() - dt.timedelta(days=31))
    WebhookDelivery.objects.create(company=company, endpoint=endpoint, event="x", status="succeeded")
    assert purge_webhook_deliveries() == 1
    assert WebhookDelivery.objects.count() == 1


# --- The address guard ----------------------------------------------------------------------------
def test_only_public_https_addresses_are_allowed(settings, monkeypatch):
    settings.AUTOMATION_ALLOW_PRIVATE_WEBHOOKS = False
    with pytest.raises(outbound.AddressRefused, match="https"):
        outbound.check_url("http://example.com/hook")
    with pytest.raises(outbound.AddressRefused, match="public internet"):
        outbound.check_url("https://127.0.0.1/hook")
    with pytest.raises(outbound.AddressRefused, match="user name"):
        outbound.check_url("https://me:pw@example.com/hook")

    def fake_dns(host, port, *args, **kwargs):
        ip = {"inside.example": "10.0.0.5", "public.example": "93.184.216.34"}[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns)
    with pytest.raises(outbound.AddressRefused):
        outbound.check_url("https://inside.example/hook")
    assert outbound.check_url("https://public.example/hook") == "https://public.example/hook"


def test_requests_go_to_the_checked_address(settings, monkeypatch):
    """A name that changes its address between the check and the call cannot reach a private one."""
    settings.AUTOMATION_ALLOW_PRIVATE_WEBHOOKS = False
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(204)

    channel_http.transport = httpx.MockTransport(handle)
    outbound.post("https://hooks.example.com:8443/in?x=1", b"{}", {"X-Test": "1"})
    [request] = seen
    assert request.url.host == "93.184.216.34" and request.url.port == 8443
    assert request.url.path == "/in" and request.url.query == b"x=1"
    assert request.headers["Host"] == "hooks.example.com:8443"
    assert request.extensions["sni_hostname"] == "hooks.example.com"


# --- Settings → Webhooks --------------------------------------------------------------------------
def test_admin_adds_tests_and_resends_a_webhook(
    company, owner, full_plan, private_ok, receiver, django_capture_on_commit_callbacks
):
    page = logged_in(owner)
    made = page.post(
        reverse("app:settings_webhook_create"),
        {"url": "http://hooks.test/crm", "description": "ERP", "events": ["contact.created", "deal.won"]},
    )
    endpoint = WebhookEndpoint.objects.get(company=company)
    assert made.status_code == 302 and made["Location"] == reverse(
        "app:settings_webhook", args=[endpoint.public_id]
    )
    assert endpoint.events == ["contact.created", "deal.won"] and endpoint.secret.startswith("whsec_")

    detail = page.get(reverse("app:settings_webhook", args=[endpoint.public_id]))
    assert detail.status_code == 200 and endpoint.secret not in detail.content.decode()  # hidden until asked
    shown = page.post(reverse("app:settings_webhook_secret", args=[endpoint.public_id]))
    assert endpoint.secret in shown.content.decode()

    with django_capture_on_commit_callbacks(execute=True):
        page.post(reverse("app:settings_webhook_test", args=[endpoint.public_id]))
    test = WebhookDelivery.objects.get(event="webhook.test")
    assert test.status == "succeeded"
    assert hooks(receiver)[0].headers["X-Webhook-Event"] == "webhook.test"

    delivery_page = page.get(reverse("app:settings_webhook_delivery", args=[test.public_id]))
    assert b"webhook.test" in delivery_page.content and delivery_page["Cache-Control"] == "no-store"
    with django_capture_on_commit_callbacks(execute=True):
        page.post(reverse("app:settings_webhook_resend", args=[test.public_id]))
    assert WebhookDelivery.objects.filter(event_id=test.event_id).count() == 2

    old_secret = endpoint.secret
    page.post(reverse("app:settings_webhook_secret", args=[endpoint.public_id]), {"rotate": "1"})
    endpoint.refresh_from_db()
    assert endpoint.secret != old_secret

    page.post(reverse("app:settings_webhook_toggle", args=[endpoint.public_id]))
    endpoint.refresh_from_db()
    assert not endpoint.is_active
    assert webhooks.listeners(company.pk) == {}  # the cache knows at once

    page.post(reverse("app:settings_webhook_delete", args=[endpoint.public_id]))
    assert not WebhookEndpoint.objects.exists() and not WebhookDelivery.objects.exists()
    for action in ("webhook.created", "webhook.secret_rotated", "webhook.paused", "webhook.deleted"):
        assert AuditLog.objects.filter(action=action).exists(), action


def test_webhook_form_refuses_private_addresses_and_needs_events(company, owner, full_plan, settings):
    settings.AUTOMATION_ALLOW_PRIVATE_WEBHOOKS = False
    page = logged_in(owner)
    answer = page.post(
        reverse("app:settings_webhook_create"), {"url": "https://localhost/hook", "events": []}
    )
    text = answer.content.decode()
    assert (
        answer.status_code == 200
        and "not on the public internet" in text
        and "Tick at least one event" in text
    )
    assert not WebhookEndpoint.objects.exists()


def test_webhook_pages_need_the_permission_and_the_feature(company, owner, make_user, full_plan, plan):
    agent = make_user(company, "agent")
    assert logged_in(agent).get(reverse("app:settings_webhooks")).status_code == 403
    plan.features = {"sms": True}
    plan.save()
    assert logged_in(owner).get(reverse("app:settings_webhooks")).status_code == 403
