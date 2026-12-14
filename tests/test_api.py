"""Public API (Phase 11): keys, scopes, rate limits, the endpoints, docs and the settings page.

Providers are mocked with httpx.MockTransport (apps.channels.http.transport): nothing leaves the test.
"""

import datetime as dt
import json

import httpx
import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from apps.api import keys as api_keys
from apps.api.catalog import SCOPES
from apps.api.models import ApiKey
from apps.channels import http as channel_http
from apps.channels import services as channel_services
from apps.channels.models import MessageTemplate
from apps.companies.models import FEATURES, Company
from apps.core.models import AuditLog
from apps.crm.models import Contact
from apps.inbox import services as inbox
from apps.inbox.models import Conversation, Message
from apps.sales.models import Deal
from apps.tickets.models import Ticket

from .conftest import logged_in


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()  # rate limit counters and "who listens" live in the cache
    yield
    cache.clear()
    channel_http.transport = None


@pytest.fixture
def full_plan(plan):
    plan.features = dict.fromkeys(FEATURES, True)
    plan.max_channels = 10
    plan.save()
    return plan


def make_key(company, scopes=None, **extra) -> str:
    full, prefix, digest = api_keys.new_key()
    ApiKey.objects.create(
        company=company, name="Shop", prefix=prefix, key_hash=digest, scopes=list(scopes or SCOPES), **extra
    )
    return full


class Api:
    """A Django test client that sends the key and JSON."""

    def __init__(self, client, key):
        self.client, self.key = client, key

    def _headers(self, extra):
        return {"HTTP_AUTHORIZATION": f"Bearer {self.key}", **extra}

    def get(self, path, params=None, **extra):
        return self.client.get(path, params or {}, **self._headers(extra))

    def post(self, path, data=None, **extra):
        return self.client.post(
            path, json.dumps(data or {}), content_type="application/json", **self._headers(extra)
        )

    def patch(self, path, data=None, **extra):
        return self.client.patch(
            path, json.dumps(data or {}), content_type="application/json", **self._headers(extra)
        )

    def delete(self, path, **extra):
        return self.client.delete(path, **self._headers(extra))


@pytest.fixture
def api(client, company, full_plan):
    return Api(client, make_key(company))


def url(name, *args):
    return reverse(f"api:{name}", args=args)


@pytest.fixture
def provider():
    calls = []

    def install(handler):
        def record(request):
            calls.append(request)
            return handler(request)

        channel_http.transport = httpx.MockTransport(record)
        return calls

    return install


@pytest.fixture
def sms_channel(company, owner, full_plan):
    return channel_services.create_channel(
        company,
        channel_type="sms",
        name="SMS",
        credentials={"api_url": "https://sms.test/api", "api_key": "key-123", "sender_id": "8809600000000"},
        settings={},
        external_id="",
        by=owner,
    )


@pytest.fixture
def whatsapp(company, owner, full_plan):
    return channel_services.create_channel(
        company,
        channel_type="whatsapp",
        name="WhatsApp",
        credentials={"waba_id": "waba", "access_token": "tok"},
        settings={},
        external_id="111",
        by=owner,
    )


def sms_ok(request):
    endpoint = request.url.path.rsplit("/", 1)[-1]
    if endpoint == "send":
        return httpx.Response(200, json={"code": "445000", "campaign_id": "C-1"})
    return httpx.Response(404)


# --- Keys and access ------------------------------------------------------------------------------
def test_no_key_wrong_key_revoked_and_expired_are_refused(client, company, full_plan):
    no_key = client.get(url("me"))
    assert no_key.status_code == 401
    assert no_key.json()["error"]["code"] == "unauthorized"
    assert no_key["WWW-Authenticate"].startswith("Bearer")

    wrong = Api(client, "ock_abcdefgh_" + "x" * 40).get(url("me"))
    assert wrong.status_code == 401 and "not valid" in wrong.json()["error"]["message"]
    assert Api(client, "not-a-key").get(url("me")).status_code == 401

    revoked = make_key(company, revoked_at=timezone.now())
    assert "revoked" in Api(client, revoked).get(url("me")).json()["error"]["message"]
    expired = make_key(company, expires_at=timezone.now() - dt.timedelta(minutes=1))
    assert "expired" in Api(client, expired).get(url("me")).json()["error"]["message"]


def test_me_shows_the_company_and_scopes_and_marks_the_key_used(client, company, full_plan):
    key = make_key(company, ["contacts:read"])
    answer = Api(client, key).get(url("me"), HTTP_X_FORWARDED_FOR="1.2.3.4")
    assert answer.status_code == 200
    assert answer.json() == {
        "company": company.name,
        "key": "Shop",
        "scopes": ["contacts:read"],
        "rate_limit": "120/min",
    }
    stored = ApiKey.objects.get(company=company)
    assert stored.last_used_at is not None and stored.last_used_ip == "127.0.0.1"
    assert key not in stored.key_hash and len(stored.key_hash) == 64  # only a fingerprint is kept
    # The key also works as X-Api-Key.
    assert client.get(url("me"), HTTP_X_API_KEY=key).status_code == 200


def test_plan_without_the_api_and_inactive_companies_are_refused(client, company, plan):
    key = make_key(company)
    plan.features = {"sms": True}
    plan.save()
    refused = Api(client, key).get(url("me"))
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "not_in_plan"

    plan.features = dict.fromkeys(FEATURES, True)
    plan.save()
    Company.objects.filter(pk=company.pk).update(status=Company.Status.SUSPENDED)
    suspended = Api(client, key).get(url("me"))
    assert suspended.status_code == 403 and suspended.json()["error"]["code"] == "company_inactive"


def test_a_key_does_only_what_its_scopes_allow(client, company, full_plan):
    reader = Api(client, make_key(company, ["contacts:read"]))
    assert reader.get(url("contact-list")).status_code == 200
    refused = reader.post(url("contact-list"), {"full_name": "X"})
    assert refused.status_code == 403
    assert refused.json()["error"] == {
        "code": "missing_scope",
        "message": "This API key does not have the scope contacts:write.",
    }
    assert reader.get(url("deal-list")).json()["error"]["code"] == "missing_scope"
    # Channels need either conversations:read or messages:send.
    sender = Api(client, make_key(company, ["messages:send"]))
    assert sender.get(url("channel-list")).status_code == 200


def test_deal_scopes_need_the_sales_part_of_the_plan(client, company, full_plan):
    full_plan.features = {**full_plan.features, "sales": False}
    full_plan.save()
    answer = Api(client, make_key(company)).get(url("deal-list"))
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "not_in_plan"


def test_rate_limit_per_key_with_headers(client, company, full_plan, settings):
    settings.API_RATE_LIMIT = "3/min"
    api = Api(client, make_key(company))
    first = api.get(url("me"))
    assert first["X-RateLimit-Limit"] == "3" and first["X-RateLimit-Remaining"] == "2"
    api.get(url("me"))
    assert api.get(url("me"))["X-RateLimit-Remaining"] == "0"
    limited = api.get(url("me"))
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited["Retry-After"]) > 0
    # Another key of the same company has its own allowance.
    assert Api(client, make_key(company)).get(url("me")).status_code == 200


def test_many_wrong_keys_lock_the_address_for_a_minute(client, company, full_plan):
    good = make_key(company)
    for _n in range(20):
        Api(client, "ock_abcdefgh_" + "y" * 40).get(url("me"))
    locked = Api(client, good).get(url("me"))
    assert locked.status_code == 429


# --- Contacts -------------------------------------------------------------------------------------
def test_contacts_create_list_change_and_delete(api, company):
    made = api.post(
        url("contact-list"),
        {"full_name": "Rahim Uddin", "mobile": "01712345678", "email": "Rahim@Example.com", "tags": ["VIP"]},
    )
    assert made.status_code == 201, made.json()
    data = made.json()
    assert data["mobile"] == "+8801712345678" and data["email"] == "rahim@example.com"
    assert data["tags"] == ["VIP"] and data["source"] == "api"
    contact = Contact.objects.get(public_id=data["id"])
    assert contact.company == company and contact.created_by is None

    duplicate = api.post(url("contact-list"), {"full_name": "Again", "mobile": "+8801712345678"})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["existing"] == data["id"]

    Contact.objects.create(company=company, full_name="Karim", mobile="+8801811111111")
    listed = api.get(url("contact-list"), {"mobile": "01712345678"}).json()
    assert listed["count"] == 1 and listed["results"][0]["id"] == data["id"]
    assert api.get(url("contact-list"), {"search": "kari"}).json()["count"] == 1
    assert api.get(url("contact-list"), {"tag": "vip"}).json()["count"] == 1
    assert api.get(url("contact-list"), {"per_page": 1}).json()["next"]

    changed = api.patch(url("contact-detail", data["id"]), {"lifecycle_stage": "customer", "tags": ["Paid"]})
    assert changed.status_code == 200
    assert changed.json()["lifecycle_stage"] == "customer" and changed.json()["tags"] == ["Paid"]
    assert api.patch(url("contact-detail", data["id"]), {"mobile": "+8801811111111"}).status_code == 409

    assert api.delete(url("contact-detail", data["id"])).status_code == 204
    assert api.get(url("contact-detail", data["id"])).status_code == 404
    contact.refresh_from_db()
    assert contact.deleted_at is not None  # soft delete, like the web app
    log = AuditLog.objects.filter(action="api.contact_deleted").get()
    assert log.changes["api_key"].startswith("Shop")


def test_contact_errors_name_the_fields(api, company):
    bad = api.post(url("contact-list"), {"mobile": "12", "custom_fields": {"nope": 1}})
    assert bad.status_code == 400
    error = bad.json()["error"]
    assert error["code"] == "invalid"
    assert set(error["fields"]) == {"mobile", "custom_fields"}
    empty = api.post(url("contact-list"), {})
    assert empty.json()["error"]["message"] == "Give at least a name, a mobile number or an email."
    not_json = api.client.post(
        url("contact-list"), "x=1", content_type="text/plain", HTTP_AUTHORIZATION=f"Bearer {api.key}"
    )
    assert not_json.status_code == 415


def test_contact_plan_limit_is_a_403(api, full_plan):
    full_plan.max_contacts = 1
    full_plan.save()
    assert api.post(url("contact-list"), {"full_name": "One"}).status_code == 201
    full = api.post(url("contact-list"), {"full_name": "Two"})
    assert full.status_code == 403 and full.json()["error"]["code"] == "plan_limit"


def test_updated_since_filter_and_bad_values(api, company):
    old = Contact.objects.create(company=company, full_name="Old")
    Contact.objects.filter(pk=old.pk).update(updated_at=timezone.now() - dt.timedelta(days=3))
    Contact.objects.create(company=company, full_name="New")
    since = (timezone.now() - dt.timedelta(days=1)).isoformat()
    names = [c["full_name"] for c in api.get(url("contact-list"), {"updated_since": since}).json()["results"]]
    assert names == ["New"]
    assert api.get(url("contact-list"), {"updated_since": "yesterday"}).status_code == 400


# --- Messages -------------------------------------------------------------------------------------
def test_send_sms_to_a_number_makes_the_contact_and_sends_once(
    api, company, sms_channel, provider, django_capture_on_commit_callbacks
):
    calls = provider(sms_ok)
    body = {
        "channel": str(sms_channel.public_id),
        "to": "01711000000",
        "name": "Nadia",
        "text": "Order shipped",
    }
    with django_capture_on_commit_callbacks(execute=True):
        sent = api.post(url("message-list"), body, HTTP_IDEMPOTENCY_KEY="order-1042")
    assert sent.status_code == 201, sent.json()
    data = sent.json()
    assert data["sender"] == "api" and data["sender_name"] == "Shop" and data["direction"] == "out"
    message = Message.objects.get(public_id=data["id"])
    assert message.sender_type == Message.Sender.API and message.sender_user is None
    assert message.status == "sent" and message.provider_message_id == "C-1"
    contact = message.conversation.contact
    assert contact.full_name == "Nadia" and contact.mobile == "+8801711000000" and contact.source == "api"
    assert message.conversation.assigned_to is None
    assert len(calls) == 1

    # The same Idempotency-Key: the same message, nothing sent again.
    with django_capture_on_commit_callbacks(execute=True):
        again = api.post(url("message-list"), body, HTTP_IDEMPOTENCY_KEY="order-1042")
    assert again.status_code == 200 and again.json()["id"] == data["id"]
    assert len(calls) == 1 and Message.objects.filter(direction="out").count() == 1

    followed = api.get(url("message-detail", data["id"]))
    assert followed.json()["status"] == "sent"
    # Messages sent through the API count against the plan's monthly messages.
    from apps.billing import limits

    assert limits.counted_messages(company, timezone.localdate()) == 1


def test_reply_in_a_conversation_and_list_its_messages(
    api, company, owner, sms_channel, provider, django_capture_on_commit_callbacks
):
    provider(sms_ok)
    contact = Contact.objects.create(company=company, full_name="Rahim", mobile="+8801711000001")
    with django_capture_on_commit_callbacks(execute=True):
        conversation, _first = inbox.start_conversation(sms_channel, contact, user=owner, body="Hi")
        inbox.add_note(conversation, user=owner, body="secret note")
        reply = api.post(url("message-list"), {"conversation": str(conversation.public_id), "text": "Thanks"})
    assert reply.status_code == 201
    listed = api.get(url("conversation-messages", conversation.public_id)).json()
    assert [m["text"] for m in listed["results"]] == ["Thanks", "Hi"]  # newest first, no notes
    assert listed["results"][1]["sender"] == "agent"
    conversations = api.get(url("conversation-list"), {"contact": str(contact.public_id)}).json()
    assert conversations["count"] == 1
    assert conversations["results"][0]["channel"]["type"] == "sms"


def test_whatsapp_needs_a_template_to_write_first(
    api, company, whatsapp, provider, django_capture_on_commit_callbacks
):
    calls = provider(lambda request: httpx.Response(200, json={"messages": [{"id": "wamid.api"}]}))
    MessageTemplate.objects.create(
        company=company,
        channel_account=whatsapp,
        name="order_update",
        language="en",
        status="approved",
        body="Hello {{1}}, order {{2}} is on the way.",
    )
    base = {"channel": str(whatsapp.public_id), "to": "+8801711222333"}
    refused = api.post(url("message-list"), {**base, "text": "free text"})
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "cannot_send"
    assert not Conversation.objects.filter(company=company).exists()  # nothing half made

    missing = api.post(url("message-list"), {**base, "template": {"name": "order_update", "language": "en"}})
    assert missing.status_code == 400 and "2 values" in missing.json()["error"]["message"]
    unknown = api.post(url("message-list"), {**base, "template": {"name": "nope", "language": "en"}})
    assert unknown.status_code == 400

    template = {"name": "order_update", "language": "en", "variables": ["Sadia", "1042"]}
    with django_capture_on_commit_callbacks(execute=True):
        sent = api.post(url("message-list"), {**base, "template": template})
    assert sent.status_code == 201, sent.json()
    assert sent.json()["text"] == "Hello Sadia, order 1042 is on the way."
    assert sent.json()["kind"] == "template" and sent.json()["status"] == "queued"  # answered at once
    assert Message.objects.get(public_id=sent.json()["id"]).status == "sent"  # then delivered
    assert json.loads(calls[-1].content)["template"]["name"] == "order_update"


def test_send_errors(api, company, sms_channel):
    channel = str(sms_channel.public_id)
    assert api.post(url("message-list"), {"text": "x"}).status_code == 400
    assert api.post(url("message-list"), {"channel": channel, "text": "x"}).status_code == 400
    bad_number = api.post(url("message-list"), {"channel": channel, "to": "12", "text": "x"})
    assert bad_number.status_code == 400 and "to" in bad_number.json()["error"]["fields"]
    no_text = api.post(url("message-list"), {"channel": channel, "to": "01711000000"})
    assert no_text.status_code == 400
    other = api.post(
        url("message-list"), {"channel": "00000000-0000-0000-0000-000000000000", "to": "1", "text": "x"}
    )
    assert other.status_code == 400 and "channel" in other.json()["error"]["fields"]


def test_monthly_message_limit_is_a_403_plan_limit(api, company, sms_channel, full_plan, provider):
    provider(sms_ok)
    full_plan.monthly_messages = 0
    full_plan.save()
    body = {"channel": str(sms_channel.public_id), "to": "01711000000", "text": "x"}
    answer = api.post(url("message-list"), body)
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "plan_limit"
    assert not Message.objects.filter(direction="out").exists()
    assert not Conversation.objects.filter(company=company).exists()


# --- Deals and tickets ----------------------------------------------------------------------------
def test_deals_create_move_to_won_and_filter(api, company):
    contact = Contact.objects.create(company=company, full_name="Rahim")
    pipelines = api.get(url("pipeline-list")).json()
    pipeline = pipelines[0]
    won = next(s for s in pipeline["stages"] if s["kind"] == "won")
    made = api.post(
        url("deal-list"), {"title": "100 shirts", "value": "25000", "contact": str(contact.public_id)}
    )
    assert made.status_code == 201, made.json()
    deal = made.json()
    assert (
        deal["status"] == "open" and deal["value"] == "25000.00" and deal["contact"]["full_name"] == "Rahim"
    )
    assert deal["pipeline"]["id"] == pipeline["id"] and deal["owner"] is None

    moved = api.patch(url("deal-detail", deal["id"]), {"stage": won["id"]})
    assert moved.status_code == 200 and moved.json()["status"] == "won"
    assert Deal.objects.get(public_id=deal["id"]).closed_at is not None
    assert api.get(url("deal-list"), {"status": "won"}).json()["count"] == 1
    assert api.get(url("deal-list"), {"status": "open"}).json()["count"] == 0

    wrong = api.post(url("deal-list"), {"title": "x", "contact": "00000000-0000-0000-0000-000000000000"})
    assert wrong.status_code == 400 and "contact" in wrong.json()["error"]["fields"]


def test_tickets_create_and_change(api, company):
    made = api.post(url("ticket-list"), {"subject": "Refund", "priority": "high"})
    assert made.status_code == 201, made.json()
    ticket = made.json()
    assert ticket["code"].endswith("1") and ticket["source"] == "api" and ticket["priority"] == "high"
    assert ticket["resolve_due"] is not None  # the SLA applies, like any ticket

    changed = api.patch(url("ticket-detail", ticket["id"]), {"status": "resolved", "subject": "Refund 1042"})
    assert changed.status_code == 200
    assert changed.json()["status"] == "resolved" and changed.json()["subject"] == "Refund 1042"
    assert Ticket.objects.get(public_id=ticket["id"]).resolved_at is not None
    assert api.get(url("ticket-list"), {"status": "resolved"}).json()["count"] == 1


# --- Isolation ------------------------------------------------------------------------------------
def test_a_key_never_sees_another_company(client, company, other_company, full_plan, owner):
    theirs = Contact.objects.create(company=other_company, full_name="Theirs", mobile="+8801999999999")
    api = Api(client, make_key(company))
    assert api.get(url("contact-detail", theirs.public_id)).status_code == 404
    assert api.patch(url("contact-detail", theirs.public_id), {"full_name": "x"}).status_code == 404
    assert api.delete(url("contact-detail", theirs.public_id)).status_code == 404
    assert api.get(url("contact-list")).json()["count"] == 0
    # The same number in my company is not a duplicate of theirs.
    assert api.post(url("contact-list"), {"full_name": "Mine", "mobile": "+8801999999999"}).status_code == 201
    deal_with_their_contact = api.post(url("deal-list"), {"title": "x", "contact": str(theirs.public_id)})
    assert deal_with_their_contact.status_code == 400


# --- Docs -----------------------------------------------------------------------------------------
def test_docs_page_schema_and_example(client, db):
    page = client.get(reverse("api:docs"))
    assert page.status_code == 200
    text = page.content.decode()
    for words in (
        "Send a message",
        "messages:send",
        "X-Webhook-Signature",
        "contact.created",
        "Idempotency-Key",
    ):
        assert words in text
    schema = client.get(reverse("api:schema")).json()
    assert schema["openapi"].startswith("3.")
    assert "/api/v1/messages/" in schema["paths"]
    assert schema["components"]["securitySchemes"]["ApiKey"]["scheme"] == "bearer"
    assert client.get(reverse("api:schema"), {"format": "yaml"}).content.startswith(b"openapi:")
    example = client.get(reverse("api:example", args=["api_example.py"]))
    assert example.status_code == 200 and b"Idempotency-Key" in example.content
    assert client.get(reverse("api:example", args=["settings.py"])).status_code == 404


def test_docs_page_needs_no_login_and_logged_in_users_see_it_too(client, owner):
    assert logged_in(owner).get(reverse("api:docs")).status_code == 200


# --- Settings → API keys --------------------------------------------------------------------------
def test_admin_makes_a_key_sees_it_once_and_revokes_it(client, company, owner, full_plan):
    page = logged_in(owner)
    response = page.post(
        reverse("app:settings_api"), {"name": "Online shop", "scopes": ["contacts:read", "messages:send"]}
    )
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    key = ApiKey.objects.get(company=company)
    shown = response.content.decode()
    full = shown.split('id="new-key-value" value="', 1)[1].split('"', 1)[0]
    assert full.startswith(f"ock_{key.prefix}_") and api_keys.matches(full, key.key_hash)
    assert key.scopes == ["contacts:read", "messages:send"] and key.created_by == owner
    assert full not in page.get(reverse("app:settings_api")).content.decode()  # shown only once
    assert AuditLog.objects.filter(action="api.key_created").exists()

    api = Api(client, full)
    assert api.get(url("me")).status_code == 200
    page.post(reverse("app:settings_api_revoke", args=[key.public_id]))
    assert api.get(url("me")).status_code == 401


def test_key_form_errors_and_who_may_open_it(company, owner, make_user, full_plan, plan):
    page = logged_in(owner)
    bad = page.post(reverse("app:settings_api"), {"name": "", "scopes": []})
    assert bad.status_code == 200 and not ApiKey.objects.exists()
    assert "Tick at least one thing" in bad.content.decode()
    agent = make_user(company, "agent")
    assert logged_in(agent).get(reverse("app:settings_api")).status_code == 403
    plan.features = {"sms": True}
    plan.save()
    without = page.post(reverse("app:settings_api"), {"name": "x", "scopes": ["contacts:read"]})
    assert without.status_code == 403 and not ApiKey.objects.exists()  # "not in your plan" page


def test_settings_menu_shows_api_sections_only_with_the_feature(company, owner, plan):
    page = logged_in(owner)
    plan.features = dict.fromkeys(FEATURES, True)
    plan.save()
    assert reverse("app:settings_api") in page.get(reverse("app:settings_company")).content.decode()
    plan.features = {"sms": True}
    plan.save()
    assert reverse("app:settings_api") not in page.get(reverse("app:settings_company")).content.decode()
