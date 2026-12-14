"""Channels (Phase 5-6): adapters, webhooks and window rules.

Every provider is mocked with httpx.MockTransport (apps.channels.http.transport): no test reaches
sms_server, Meta or Telegram.
"""

import datetime as dt
import hashlib
import hmac
import json
from email.message import EmailMessage
from unittest import mock
from urllib.parse import parse_qs

import httpx
import pytest
from django.urls import reverse
from django.utils import timezone

from apps.channels import http as channel_http
from apps.channels import services as channel_services
from apps.channels.adapters import get_adapter
from apps.channels.adapters.base import InboundMessage
from apps.channels.adapters.email import clean_html, parse_email
from apps.channels.adapters.sms import api_base, sms_parts
from apps.channels.models import ChannelAccount, MessageTemplate, WebhookEvent
from apps.channels.tasks import poll_sms_reports
from apps.crm.models import Contact
from apps.inbox import services as inbox
from apps.inbox.models import Conversation, Message

from .conftest import logged_in

APP_SECRET = "test-app-secret"  # test value only


class Provider:
    """A fake provider: records every request and answers with the given handler."""

    def __init__(self, handler):
        self.calls = []
        self.handler = handler

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        return self.handler(request)


@pytest.fixture
def provider():
    holder = {}

    def install(handler):
        fake = Provider(handler)
        channel_http.transport = httpx.MockTransport(fake)
        holder["fake"] = fake
        return fake

    yield install
    channel_http.transport = None


@pytest.fixture
def features(plan):
    plan.features = {
        "website_chat": True,
        "sms": True,
        "email": True,
        "whatsapp": True,
        "messenger": True,
        "instagram": True,
        "telegram": True,
    }
    plan.max_channels = 10
    plan.save()
    return plan


def make_channel(company, owner, channel_type, external_id="", credentials=None, settings=None, name=None):
    return channel_services.create_channel(
        company,
        channel_type=channel_type,
        name=name or channel_type.title(),
        credentials=credentials or {},
        settings=settings or {},
        external_id=external_id,
        by=owner,
    )


def form_of(request: httpx.Request) -> dict:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


# --- SMS ------------------------------------------------------------------------------------------
def test_sms_parts_follow_sms_server_rules():
    assert sms_parts("")["parts"] == 0
    assert sms_parts("a" * 160) == {"length": 160, "parts": 1, "encoding": "text"}
    assert sms_parts("a" * 161)["parts"] == 2
    assert sms_parts("আ" * 70) == {"length": 70, "parts": 1, "encoding": "unicode"}
    assert sms_parts("আ" * 71)["parts"] == 2
    assert api_base("https://sms.example.com/api/v1/send/") == "https://sms.example.com/api/v1"


@pytest.fixture
def sms_channel(company, owner, features):
    return make_channel(
        company,
        owner,
        "sms",
        credentials={"api_url": "https://sms.test/api", "api_key": "key-123", "sender_id": "8809600000000"},
    )


def test_sms_send_delivery_report_and_failure(
    company, owner, sms_channel, provider, django_capture_on_commit_callbacks
):
    def handler(request):
        endpoint = request.url.path.rsplit("/", 1)[-1]
        data = form_of(request)
        assert data["api_key"] == "key-123"
        if endpoint == "send":
            assert data["contacts"] == "8801711000000"
            return httpx.Response(200, json={"code": "445000", "campaign_id": "C-77"})
        if endpoint == "sms-campaign-report":
            return httpx.Response(
                200, json={"code": "445000", "reports": [{"delivery_report": "DELIVERED", "success": True}]}
            )
        return httpx.Response(404)

    fake = provider(handler)
    contact = Contact.objects.create(company=company, full_name="Rahim", mobile="+8801711000000")
    with django_capture_on_commit_callbacks(execute=True):
        conversation, _msg = inbox.start_conversation(
            sms_channel, contact, user=owner, body="Your order is ready"
        )
    message = conversation.messages.get()
    assert message.status == "sent"
    assert message.provider_message_id == "C-77"
    assert message.payload["sms"]["parts"] == 1
    sent = form_of(fake.calls[0])
    assert sent["msg"] == "Your order is ready" and sent["senderid"] == "8809600000000"

    # Delivery status comes from polling sms-campaign-report.
    with django_capture_on_commit_callbacks(execute=True):
        assert poll_sms_reports() == 1
    message.refresh_from_db()
    assert message.status == "delivered"


def test_sms_refused_by_gateway_is_failed_with_reason(
    company, owner, sms_channel, provider, django_capture_on_commit_callbacks
):
    provider(lambda request: httpx.Response(200, json={"code": "445040", "message": "low balance"}))
    contact = Contact.objects.create(company=company, full_name="Karim", mobile="+8801811000000")
    with django_capture_on_commit_callbacks(execute=True):
        conversation, _msg = inbox.start_conversation(sms_channel, contact, user=owner, body="Hello")
    message = conversation.messages.get()
    assert message.status == "failed"
    assert message.error


def test_sms_balance_check(sms_channel, provider):
    provider(lambda request: httpx.Response(200, json={"code": "445000", "balance": "120.50 tk"}))
    ok, text = get_adapter(sms_channel).test_connection()
    assert ok and "120.50" in text


# --- Email ----------------------------------------------------------------------------------------
def raw_email(subject="Order 55", body="Where is my order?", message_id="<m1@customer.test>", **headers):
    mail = EmailMessage()
    mail["From"] = "Nadia Islam <nadia@customer.test>"
    mail["To"] = "support@alpha.test"
    mail["Subject"] = subject
    mail["Message-ID"] = message_id
    for key, value in headers.items():
        mail[key.replace("_", "-")] = value
    mail.set_content(body)
    mail.add_alternative(
        f"<p>{body}</p><script>alert(1)</script><img src=x onerror=alert(2)>", subtype="html"
    )
    return mail.as_bytes()


def test_parse_email_cleans_html_and_reads_thread_refs():
    inbound = parse_email(raw_email(In_Reply_To="<out1@alpha.test>"), mailbox="support@alpha.test")
    assert inbound.email == "nadia@customer.test"
    assert inbound.name == "Nadia Islam"
    assert inbound.subject == "Order 55"
    assert inbound.body.startswith("Where is my order?")
    assert "<script" not in inbound.html and "onerror" not in inbound.html
    assert "<out1@alpha.test>" in inbound.thread_refs
    assert "<b>x</b>" in clean_html("<b>x</b><iframe src=//evil></iframe>")


def test_email_reply_threads_into_the_same_conversation(company, owner, features):
    channel = make_channel(company, owner, "email", external_id="support@alpha.test")
    first = inbox.receive(channel, parse_email(raw_email(), mailbox="support@alpha.test"))
    conversation = first.conversation
    assert conversation.subject == "Order 55"
    inbox.set_status(conversation, "resolved", by=owner)
    reply = parse_email(
        raw_email(
            subject="Re: Order 55",
            body="Thanks!",
            message_id="<m2@customer.test>",
            References="<m1@customer.test>",
        ),
        mailbox="support@alpha.test",
    )
    second = inbox.receive(channel, reply)
    assert second.conversation_id == conversation.pk  # reopened, not a new one
    conversation.refresh_from_db()
    assert conversation.status == "open"


def test_email_send_uses_smtp_with_thread_headers(
    company, owner, features, monkeypatch, django_capture_on_commit_callbacks
):
    sent = []

    class FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def ehlo(self):
            pass

        def starttls(self, **kwargs):
            pass

        def login(self, *args):
            pass

        def send_message(self, mail, **kwargs):
            sent.append(mail)

        def sendmail(self, from_addr, to_addrs, raw):
            import email
            from email import policy

            sent.append(email.message_from_bytes(raw, policy=policy.default))

        def quit(self):
            pass

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    import smtplib

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    channel = make_channel(
        company,
        owner,
        "email",
        external_id="support@alpha.test",
        credentials={
            "from_email": "support@alpha.test",
            "smtp_host": "smtp.alpha.test",
            "smtp_port": 587,
            "smtp_security": "starttls",
            "smtp_username": "support@alpha.test",
            "smtp_password": "x",
        },
        settings={"signature": "-- {agent}, Alpha"},
    )
    first = inbox.receive(channel, parse_email(raw_email(), mailbox="support@alpha.test"))
    with django_capture_on_commit_callbacks(execute=True):
        message = inbox.send_message(first.conversation, user=owner, body="It ships today.")
    message.refresh_from_db()
    assert message.status == "sent", message.error
    mail = sent[0]
    assert mail["To"].endswith("nadia@customer.test") or "nadia@customer.test" in mail["To"]
    assert mail["Subject"] == "Re: Order 55"
    assert mail["In-Reply-To"] == "<m1@customer.test>"
    text = mail.get_body(("plain",)).get_content()
    assert owner.get_short_name() in text
    assert text.count("-- ") == 1, text  # the company's own "-- " line is not doubled


# --- Meta webhooks (WhatsApp, Messenger, Instagram) -------------------------------------------------
def signed_post(client, payload, secret=APP_SECRET):
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        reverse("webhooks:meta"),
        data=body,
        content_type="application/json",
        HTTP_X_HUB_SIGNATURE_256=signature,
    )


def whatsapp_payload(
    phone_id="111", wa_id="8801711222333", text="Hi there", message_id="wamid.1", statuses=None
):
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": phone_id}}
    if text is not None:
        value["contacts"] = [{"profile": {"name": "Sadia"}, "wa_id": wa_id}]
        value["messages"] = [
            {
                "from": wa_id,
                "id": message_id,
                "timestamp": str(int(timezone.now().timestamp())),
                "type": "text",
                "text": {"body": text},
            }
        ]
    if statuses:
        value["statuses"] = statuses
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "waba", "changes": [{"field": "messages", "value": value}]}],
    }


@pytest.fixture
def whatsapp(company, owner, features):
    return make_channel(
        company, owner, "whatsapp", external_id="111", credentials={"waba_id": "waba", "access_token": "tok"}
    )


def test_meta_webhook_verification(client, settings):
    settings.META_VERIFY_TOKEN = "verify-me"
    ok = client.get(
        reverse("webhooks:meta"),
        {"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"},
    )
    assert ok.status_code == 200 and ok.content == b"42"
    bad = client.get(
        reverse("webhooks:meta"), {"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"}
    )
    assert bad.status_code == 403


def test_meta_webhook_rejects_bad_signature(client, settings, whatsapp):
    settings.META_APP_SECRET = APP_SECRET
    response = signed_post(client, whatsapp_payload(), secret="wrong")
    assert response.status_code == 403
    assert not WebhookEvent.objects.exists()


def test_meta_webhook_without_configured_secret_is_refused(client, settings, whatsapp):
    settings.META_APP_SECRET = ""
    assert signed_post(client, whatsapp_payload()).status_code == 403


def test_whatsapp_inbound_status_and_duplicate(
    client, settings, whatsapp, django_capture_on_commit_callbacks
):
    settings.META_APP_SECRET = APP_SECRET
    with django_capture_on_commit_callbacks(execute=True):
        assert signed_post(client, whatsapp_payload()).status_code == 200
    message = Message.objects.get()
    assert message.body == "Hi there" and message.direction == "in"
    conversation = message.conversation
    assert conversation.contact.full_name == "Sadia"
    assert conversation.contact.mobile == "+8801711222333"
    assert conversation.unread_count == 1
    # Meta repeats webhooks: the same body is stored once, the same message id is saved once.
    with django_capture_on_commit_callbacks(execute=True):
        signed_post(client, whatsapp_payload())
        signed_post(
            client, whatsapp_payload(text="Hi there", message_id="wamid.1", wa_id="8801711222333") | {"x": 1}
        )
    assert Message.objects.count() == 1


def numbered(prefix, shape):
    """A provider answer with a new message id each call (providers never repeat ids)."""
    count = {"n": 0}

    def handler(request):
        count["n"] += 1
        return httpx.Response(200, json=shape(f"{prefix}{'' if count['n'] == 1 else count['n']}"))

    return handler


def test_whatsapp_window_rules(company, owner, whatsapp, provider, django_capture_on_commit_callbacks):
    fake = provider(numbered("wamid.out", lambda i: {"messages": [{"id": i}]}))
    inbound = InboundMessage(
        identity_type="whatsapp",
        external_user_id="8801711222333",
        name="Sadia",
        phone="+8801711222333",
        provider_message_id="wamid.in",
        body="hello",
    )
    message = inbox.receive(whatsapp, inbound)
    conversation = message.conversation
    adapter = get_adapter(whatsapp)
    assert adapter.can_send_free_text(conversation)
    with django_capture_on_commit_callbacks(execute=True):
        reply = inbox.send_message(conversation, user=owner, body="Hello Sadia")
    reply.refresh_from_db()
    assert reply.status == "sent" and reply.provider_message_id == "wamid.out"
    body = json.loads(fake.calls[-1].content)
    assert body["type"] == "text" and body["to"] == "8801711222333"
    assert fake.calls[-1].headers["Authorization"] == "Bearer tok"

    # 25 hours later: free text is refused, a template is allowed.
    Conversation.objects.filter(pk=conversation.pk).update(
        last_inbound_at=timezone.now() - dt.timedelta(hours=25)
    )
    conversation.refresh_from_db()
    assert not adapter.can_send_free_text(conversation)
    with pytest.raises(inbox.SendRefused):
        inbox.send_message(conversation, user=owner, body="Are you there?")
    template = {"name": "order_update", "language": "en", "variables": ["55"]}
    with django_capture_on_commit_callbacks(execute=True):
        sent = inbox.send_message(conversation, user=owner, body="Order 55 shipped", template=template)
    sent.refresh_from_db()
    assert sent.status == "sent" and sent.kind == "template"
    body = json.loads(fake.calls[-1].content)
    assert body["type"] == "template"
    assert body["template"]["components"][0]["parameters"] == [{"type": "text", "text": "55"}]


def test_whatsapp_send_view_enforces_the_window(
    company, owner, whatsapp, provider, django_capture_on_commit_callbacks
):
    provider(lambda request: httpx.Response(200, json={"messages": [{"id": "wamid.out"}]}))
    message = inbox.receive(
        whatsapp,
        InboundMessage(
            identity_type="whatsapp",
            external_user_id="8801711222333",
            phone="+8801711222333",
            provider_message_id="w1",
            body="hi",
        ),
    )
    conversation = message.conversation
    Conversation.objects.filter(pk=conversation.pk).update(
        last_inbound_at=timezone.now() - dt.timedelta(days=2)
    )
    template = MessageTemplate.objects.create(
        company=company,
        channel_account=whatsapp,
        name="hello",
        language="en",
        status="approved",
        body="Hello {{1}}!",
    )
    client = logged_in(owner)
    url = reverse("app:inbox_send", args=[conversation.public_id])
    refused = client.post(url, {"body": "free text"})
    assert refused.status_code == 400
    missing = client.post(url, {"template": template.public_id})
    assert missing.status_code == 400
    with django_capture_on_commit_callbacks(execute=True):
        ok = client.post(url, {"template": template.public_id, "variables": ["Sadia"]})
    assert ok.status_code == 200
    assert Message.objects.get(public_id=ok.json()["id"]).body == "Hello Sadia!"
    # The composer shows "template only" outside the window.
    page = client.get(reverse("app:inbox_composer", args=[conversation.public_id]))
    assert b"data-template-only" in page.content


def test_whatsapp_status_updates_move_forward_only(
    company, owner, whatsapp, provider, django_capture_on_commit_callbacks
):
    provider(lambda request: httpx.Response(200, json={"messages": [{"id": "wamid.out"}]}))
    message = inbox.receive(
        whatsapp,
        InboundMessage(
            identity_type="whatsapp",
            external_user_id="8801711222333",
            phone="+8801711222333",
            provider_message_id="w1",
            body="hi",
        ),
    )
    with django_capture_on_commit_callbacks(execute=True):
        reply = inbox.send_message(message.conversation, user=owner, body="ok")
    event = WebhookEvent.objects.create(
        provider="meta",
        payload=whatsapp_payload(
            text=None,
            statuses=[
                {
                    "id": "wamid.out",
                    "status": "read",
                    "timestamp": "1700000000",
                    "recipient_id": "8801711222333",
                },
                {
                    "id": "wamid.out",
                    "status": "delivered",
                    "timestamp": "1700000001",
                    "recipient_id": "8801711222333",
                },
            ],
        ),
    )
    channel_services.process_webhook(event)
    reply.refresh_from_db()
    assert reply.status == "read"


def test_whatsapp_template_sync(whatsapp, provider):
    provider(
        lambda request: httpx.Response(
            200,
            json={
                "data": [
                    {
                        "name": "order_update",
                        "language": "en",
                        "status": "APPROVED",
                        "category": "UTILITY",
                        "id": "t1",
                        "components": [{"type": "BODY", "text": "Order {{1}} is {{2}}."}],
                    }
                ]
            },
        )
    )
    assert get_adapter(whatsapp).sync_templates() == 1
    template = MessageTemplate.objects.get(channel_account=whatsapp)
    assert template.status == "approved" and template.variable_count == 2
    assert template.render(["55", "packed"]) == "Order 55 is packed."


def test_meta_webhook_for_another_companys_page_is_not_mixed(
    company, other_company, owner, features, settings, client, django_capture_on_commit_callbacks
):
    settings.META_APP_SECRET = APP_SECRET
    other_owner = other_company.users.get(is_owner=True)
    mine = make_channel(company, owner, "whatsapp", external_id="111", credentials={"access_token": "a"})
    theirs = make_channel(
        other_company, other_owner, "whatsapp", external_id="222", credentials={"access_token": "b"}
    )
    with django_capture_on_commit_callbacks(execute=True):
        signed_post(client, whatsapp_payload(phone_id="222", message_id="wamid.x"))
    message = Message.objects.get()
    assert message.channel_account == theirs
    assert message.company_id == other_company.pk
    assert not Conversation.objects.filter(channel_account=mine).exists()


def messenger_payload(page_id="900", sender="psid-1", text="Hello page", mid="m_1", watermark=None):
    event = {
        "sender": {"id": sender},
        "recipient": {"id": page_id},
        "timestamp": int(timezone.now().timestamp() * 1000),
    }
    if watermark:
        event["read"] = {"watermark": watermark}
    else:
        event["message"] = {"mid": mid, "text": text}
    return {"object": "page", "entry": [{"id": page_id, "time": 1, "messaging": [event]}]}


def test_messenger_inbound_profile_name_and_24h_tag(
    company, owner, features, provider, settings, client, django_capture_on_commit_callbacks
):
    settings.META_APP_SECRET = APP_SECRET
    channel = make_channel(
        company, owner, "messenger", external_id="900", credentials={"access_token": "page-tok"}
    )

    def handler(request):
        if request.method == "GET":
            return httpx.Response(
                200, json={"first_name": "Tania", "last_name": "Akter", "name": "Tania Akter"}
            )
        count["n"] += 1
        return httpx.Response(200, json={"recipient_id": "psid-1", "message_id": f"m_out{count['n']}"})

    count = {"n": 0}
    fake = provider(handler)
    with django_capture_on_commit_callbacks(execute=True):
        signed_post(client, messenger_payload())
    message = Message.objects.get()
    assert message.conversation.contact.full_name == "Tania Akter"
    conversation = message.conversation
    with django_capture_on_commit_callbacks(execute=True):
        inbox.send_message(conversation, user=owner, body="Hi Tania")
    sent = form_of(fake.calls[-1])
    assert sent["messaging_type"] == "RESPONSE"
    assert json.loads(sent["recipient"]) == {"id": "psid-1"}

    # Outside 24 hours: refused without the human-agent tag ...
    Conversation.objects.filter(pk=conversation.pk).update(
        last_inbound_at=timezone.now() - dt.timedelta(hours=30)
    )
    conversation.refresh_from_db()
    with pytest.raises(inbox.SendRefused):
        inbox.send_message(conversation, user=owner, body="late")
    # ... allowed up to 7 days with it, sent with the HUMAN_AGENT tag.
    channel.settings = {"human_agent": True}
    channel.save()
    conversation.channel_account = channel
    with django_capture_on_commit_callbacks(execute=True):
        late = inbox.send_message(conversation, user=owner, body="late but allowed")
    late.refresh_from_db()
    assert late.status == "sent"
    sent = form_of(fake.calls[-1])
    assert sent["messaging_type"] == "MESSAGE_TAG" and sent["tag"] == "HUMAN_AGENT"


def echo_payload(mid, text, app_id=None, page_id="900", customer="psid-1"):
    message = {"mid": mid, "text": text, "is_echo": True}
    if app_id:
        message["app_id"] = app_id
    event = {"sender": {"id": page_id}, "recipient": {"id": customer}, "timestamp": 1, "message": message}
    return {"object": "page", "entry": [{"id": page_id, "time": 1, "messaging": [event]}]}


@pytest.fixture
def messenger_chat(company, owner, features, provider, settings, client, django_capture_on_commit_callbacks):
    settings.META_APP_SECRET = APP_SECRET
    settings.META_APP_ID = "4242"
    make_channel(company, owner, "messenger", external_id="900", credentials={"access_token": "page-tok"})
    provider(lambda request: httpx.Response(200, json={"first_name": "Tania", "name": "Tania Akter"}))
    with django_capture_on_commit_callbacks(execute=True):
        signed_post(client, messenger_payload())
    return Message.objects.get().conversation


def test_echo_of_our_own_reply_is_not_saved_twice(
    messenger_chat, owner, provider, client, django_capture_on_commit_callbacks
):
    provider(lambda request: httpx.Response(200, json={"recipient_id": "psid-1", "message_id": "m_ours"}))
    with django_capture_on_commit_callbacks(execute=True):
        reply = inbox.send_message(messenger_chat, user=owner, body="Hi Tania")
    with django_capture_on_commit_callbacks(execute=True):
        # Meta echoes it with our app id: nothing new is saved.
        signed_post(client, echo_payload("m_ours", "Hi Tania", app_id="4242"))
        # A reply typed in the Page inbox (another app or none) is "sent elsewhere" and is saved.
        signed_post(client, echo_payload("m_page", "Typed in Meta Business Suite", app_id="263902037430900"))
    out = list(messenger_chat.messages.filter(direction="out").order_by("pk"))
    assert [m.pk for m in out][:1] == [reply.pk]
    assert [(m.provider_message_id, m.sender_type) for m in out] == [("m_ours", "user"), ("m_page", "system")]


def test_echo_that_arrives_before_the_send_returns_is_merged(
    messenger_chat, owner, provider, client, django_capture_on_commit_callbacks
):
    pushed = []

    channel = messenger_chat.channel_account

    def handler(request):
        # Meta's echo (no app id, as Instagram sends it) is saved while the send call is still open.
        echo = get_adapter(channel).parse_webhook(echo_payload("m_fast", "Hi again")["entry"][0]).messages[0]
        assert inbox.receive(channel, echo) is not None
        return httpx.Response(200, json={"recipient_id": "psid-1", "message_id": "m_fast"})

    provider(handler)
    with (
        mock.patch("apps.inbox.services.push_to_company", side_effect=lambda *a, **k: pushed.append(a)),
        django_capture_on_commit_callbacks(execute=True),
    ):
        reply = inbox.send_message(messenger_chat, user=owner, body="Hi again")
    reply.refresh_from_db()
    assert reply.status == "sent" and reply.provider_message_id == "m_fast"
    assert messenger_chat.messages.filter(direction="out").count() == 1
    assert any(event == "inbox.removed" for _company, event, *_ in pushed)


def test_provider_id_clash_does_not_leave_a_reply_stuck(
    messenger_chat, owner, provider, django_capture_on_commit_callbacks
):
    inbound = messenger_chat.messages.get()
    provider(lambda request: httpx.Response(200, json={"message_id": inbound.provider_message_id}))
    with django_capture_on_commit_callbacks(execute=True):
        reply = inbox.send_message(messenger_chat, user=owner, body="Odd provider")
    reply.refresh_from_db()
    assert reply.status == "sent" and reply.provider_message_id == ""
    assert messenger_chat.messages.count() == 2


def test_instagram_window_closes_after_24h(company, owner, features):
    channel = make_channel(company, owner, "instagram", external_id="ig-1", credentials={"access_token": "t"})
    message = inbox.receive(
        channel,
        InboundMessage(
            identity_type="instagram",
            external_user_id="igsid",
            name="Mim",
            provider_message_id="ig.1",
            body="hey",
        ),
    )
    conversation = message.conversation
    assert get_adapter(channel).can_send_free_text(conversation)
    Conversation.objects.filter(pk=conversation.pk).update(
        last_inbound_at=timezone.now() - dt.timedelta(hours=25)
    )
    conversation.refresh_from_db()
    assert not get_adapter(channel).can_send_free_text(conversation)


# --- Telegram -------------------------------------------------------------------------------------
def test_telegram_connect_sets_webhook_with_secret(company, owner, features, provider):
    def handler(request):
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getMe":
            return httpx.Response(
                200, json={"ok": True, "result": {"id": 555, "username": "alpha_bot", "is_bot": True}}
            )
        if method == "setWebhook":
            return httpx.Response(200, json={"ok": True, "result": True})
        if method == "getWebhookInfo":
            return httpx.Response(200, json={"ok": True, "result": {"url": "x", "pending_update_count": 0}})
        return httpx.Response(200, json={"ok": True, "result": True})

    fake = provider(handler)
    channel = make_channel(company, owner, "telegram", credentials={"bot_token": "123:ABC"})
    ok, text = channel_services.connect_and_test(channel)
    assert ok, text
    channel.refresh_from_db()
    assert channel.external_id == "555"
    assert channel.settings.get("username") == "alpha_bot"
    webhook_call = next(c for c in fake.calls if c.url.path.endswith("/setWebhook"))
    assert "/bot123:ABC/" in webhook_call.url.path
    sent = json.loads(webhook_call.content)
    assert sent["secret_token"] == channel.webhook_secret
    assert sent["url"].endswith(reverse("webhooks:telegram", args=[channel.public_id]))


def test_telegram_webhook_secret_inbound_and_reply(
    company, owner, features, provider, client, django_capture_on_commit_callbacks
):
    fake = provider(lambda request: httpx.Response(200, json={"ok": True, "result": {"message_id": 99}}))
    channel = make_channel(
        company, owner, "telegram", external_id="555", credentials={"bot_token": "123:ABC"}
    )
    update = {
        "update_id": 1,
        "message": {
            "message_id": 10,
            "date": int(timezone.now().timestamp()),
            "chat": {"id": 4242, "type": "private"},
            "from": {"id": 4242, "is_bot": False, "first_name": "Jamal", "last_name": "Uddin"},
            "text": "Price please",
        },
    }
    url = reverse("webhooks:telegram", args=[channel.public_id])
    assert client.post(url, data=update, content_type="application/json").status_code == 403
    wrong = client.post(
        url, data=update, content_type="application/json", HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="nope"
    )
    assert wrong.status_code == 403
    with django_capture_on_commit_callbacks(execute=True):
        ok = client.post(
            url,
            data=update,
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=channel.webhook_secret,
        )
        client.post(
            url,
            data=update,
            content_type="application/json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=channel.webhook_secret,
        )
    assert ok.status_code == 200
    message = Message.objects.get()
    assert message.body == "Price please"
    assert message.conversation.contact.full_name == "Jamal Uddin"
    with django_capture_on_commit_callbacks(execute=True):
        reply = inbox.send_message(message.conversation, user=owner, body="500 tk")
    reply.refresh_from_db()
    assert reply.status == "sent"
    sent = json.loads(fake.calls[-1].content)
    assert fake.calls[-1].url.path.endswith("/sendMessage")
    assert sent == {"chat_id": "4242", "text": "500 tk"} or (
        str(sent["chat_id"]) == "4242" and sent["text"] == "500 tk"
    )


def test_telegram_has_no_window(company, owner, features):
    channel = make_channel(company, owner, "telegram", external_id="555", credentials={"bot_token": "1:A"})
    message = inbox.receive(
        channel,
        InboundMessage(
            identity_type="telegram",
            external_user_id="4242",
            name="J",
            provider_message_id="4242:1",
            body="x",
        ),
    )
    Conversation.objects.filter(pk=message.conversation_id).update(
        last_inbound_at=timezone.now() - dt.timedelta(days=30)
    )
    message.conversation.refresh_from_db()
    assert get_adapter(channel).can_send_free_text(message.conversation)


# --- Channel settings -----------------------------------------------------------------------------
def test_channel_limit_and_feature_are_enforced(company, owner, plan):
    plan.features = {"website_chat": True}
    plan.max_channels = 1
    plan.save()
    client = logged_in(owner)
    assert client.get(reverse("app:settings_channel_create", args=["webchat"])).status_code == 200
    response = client.post(reverse("app:settings_channel_create", args=["webchat"]), {"name": "Site"})
    assert response.status_code == 302
    assert ChannelAccount.objects.filter(company=company).count() == 1
    again = client.post(reverse("app:settings_channel_create", args=["webchat"]), {"name": "Site 2"})
    assert again.status_code == 200 and ChannelAccount.objects.filter(company=company).count() == 1
    no_feature = client.post(reverse("app:settings_channel_create", args=["whatsapp"]), {"name": "WA"})
    assert no_feature.status_code == 200
    assert not ChannelAccount.objects.filter(type="whatsapp").exists()


def test_secrets_are_kept_when_left_empty_and_never_shown(company, owner, features, provider):
    provider(lambda request: httpx.Response(200, json={"code": "445000", "balance": "10 tk"}))
    client = logged_in(owner)
    response = client.post(
        reverse("app:settings_channel_create", args=["sms"]),
        {
            "name": "SMS",
            "api_url": "https://sms.test/api",
            "api_key": "secret-key-1",
            "sender_id": "8809600000000",
        },
    )
    channel = ChannelAccount.objects.get(type="sms")
    assert response.status_code == 302
    page = client.get(reverse("app:settings_channel", args=[channel.public_id]))
    assert b"secret-key-1" not in page.content
    client.post(
        reverse("app:settings_channel", args=[channel.public_id]),
        {
            "part": "channel",
            "name": "SMS renamed",
            "api_url": "https://sms.test/api",
            "api_key": "",
            "sender_id": "8809600000000",
        },
    )
    channel.refresh_from_db()
    assert channel.name == "SMS renamed"
    assert channel.credential("api_key") == "secret-key-1"


def test_agent_cannot_open_channel_settings(company, agent, features):
    assert logged_in(agent).get(reverse("app:settings_channels")).status_code == 403


def test_channel_with_conversations_cannot_be_deleted(company, owner, features):
    channel = make_channel(company, owner, "telegram", external_id="1", credentials={"bot_token": "1:A"})
    inbox.receive(
        channel,
        InboundMessage(identity_type="telegram", external_user_id="9", provider_message_id="9:1", body="x"),
    )
    client = logged_in(owner)
    client.post(reverse("app:settings_channel_delete", args=[channel.public_id]))
    assert ChannelAccount.objects.filter(pk=channel.pk).exists()


def test_website_chat_page_shows_the_embed_code_and_saves_the_widget(company, owner, features):
    channel = make_channel(company, owner, "webchat", name="Shop site")
    url = reverse("app:settings_channel", args=[channel.public_id])
    page = logged_in(owner).get(url)
    assert page.status_code == 200
    assert f"/widget/{channel.widget.key}.js".encode() in page.content
    assert b"just before &lt;/body&gt;." in page.content  # shown as text, not swallowed as a tag
    data = {
        "part": "widget",
        "title": "Talk to us",
        "color": "#0f766e",
        "position": "left",
        "greeting": "Hi",
        "language": "",
        "prechat_enabled": "on",
        "prechat_name": "required",
        "prechat_email": "",  # nothing chosen = do not ask
        "prechat_mobile": "optional",
        "allowed_domains_text": "shop.example.com",
    }
    response = logged_in(owner).post(url, data)
    assert response.status_code == 302, response.content[:2000]
    channel.widget.refresh_from_db()
    assert channel.widget.prechat() == {"name": "required", "email": "off", "mobile": "optional"}
    assert channel.widget.allowed_domains == ["shop.example.com"]
