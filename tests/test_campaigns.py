"""Campaigns (Phase 8): audience, opt-outs, background sending, totals, replies and unsubscribe.

The SMS server is mocked with httpx.MockTransport: no test sends a real SMS or email.
"""

import json
from urllib.parse import parse_qs

import httpx
import pytest
from django.conf import settings
from django.test import Client
from django.urls import reverse

from apps.campaigns import services
from apps.campaigns.models import Campaign, CampaignRecipient, OptOut, short_id
from apps.channels import http as channel_http
from apps.channels import services as channel_services
from apps.channels.adapters.base import InboundMessage
from apps.crm.models import Contact, Tag
from apps.inbox import services as inbox
from apps.inbox.models import ConversationEvent

from .conftest import logged_in


@pytest.fixture
def features(plan):
    plan.features = {"sms": True, "email": True, "whatsapp": True, "telegram": True, "campaigns": True}
    plan.max_channels = 10
    plan.save()
    return plan


@pytest.fixture
def sms_server():
    """A fake sms_server: records every number it was asked to send to."""

    class Fake:
        def __init__(self):
            self.calls = []
            self.numbers = []
            self.refuse = set()  # numbers whose whole call is refused (not a "stop" code)

        def __call__(self, request):
            endpoint = request.url.path.rsplit("/", 1)[-1]
            data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.calls.append((endpoint, data))
            if endpoint == "send":
                numbers = data["contacts"].split(",")
                if self.refuse & set(numbers):
                    return httpx.Response(200, json={"code": "445020", "message": "bad number"})
                self.numbers.extend(numbers)
                return httpx.Response(200, json={"code": "445000", "campaign_id": f"C-{len(self.calls)}"})
            if endpoint == "sms-campaign-report":
                rows = [
                    {"number": n, "send_status": "sent", "success": True, "delivery_report": "DELIVERED"}
                    for n in data["contacts"].split(",")
                ]
                return httpx.Response(200, json={"code": "445000", "reports": rows})
            return httpx.Response(404)

    fake = Fake()
    channel_http.transport = httpx.MockTransport(fake)
    yield fake
    channel_http.transport = None


@pytest.fixture
def sms(company, owner, features):
    return channel_services.create_channel(
        company,
        channel_type="sms",
        name="Promo SMS",
        credentials={"api_url": "https://sms.test/api", "api_key": "key-123", "sender_id": "8809600000000"},
        settings={},
        by=owner,
    )


def make_campaign(company, channel, owner, **values):
    values.setdefault("name", "Eid offer")
    values.setdefault("body", "Eid sale: 20% off this week!")
    values.setdefault("add_optout_link", False)
    values.setdefault("rate_per_minute", 1000)
    return Campaign.objects.create(company=company, channel_account=channel, created_by=owner, **values)


def run(django_capture_on_commit_callbacks, func, *args, **kwargs):
    """Call func and then everything it queued (Celery runs eagerly in tests)."""
    with django_capture_on_commit_callbacks(execute=True):
        return func(*args, **kwargs)


# --- Done when: 10,000 recipients in the background, opted out skipped, correct totals --------------
def test_ten_thousand_sms_campaign_skips_opted_out_and_counts_right(
    company, owner, sms, sms_server, django_capture_on_commit_callbacks
):
    contacts = [
        Contact(company=company, full_name=f"Customer {i}", mobile=f"+88017{i:08d}") for i in range(10_000)
    ]
    Contact.objects.bulk_create(contacts, batch_size=2000)
    ids = list(Contact.objects.filter(company=company).order_by("pk").values_list("pk", flat=True))
    # 300 said no with STOP before (kept on the contact), 200 with the unsubscribe link (OptOut rows)
    Contact.objects.filter(pk__in=ids[:300]).update(opted_out=["sms"])
    OptOut.objects.bulk_create(
        OptOut(company=company, contact_id=pk, channel_type="sms", reason=OptOut.Reason.LINK)
        for pk in ids[300:500]
    )
    Contact.objects.filter(pk__in=ids[500:600]).update(mobile="")  # 100 without a number
    for offset, pk in enumerate(ids[600:650]):  # 50 share a number with contacts 700-749
        Contact.objects.filter(pk=pk).update(mobile=f"+88017{700 + offset:08d}")
    # someone who said no to email only still gets the SMS
    Contact.objects.filter(pk=ids[700]).update(opted_out=["email"])
    opted_out_numbers = set(Contact.objects.filter(pk__in=ids[:500]).values_list("mobile", flat=True))

    campaign = make_campaign(company, sms, owner)
    estimate = services.estimate(campaign)
    # the preview counts what will really be sent: a shared number once
    assert estimate == {
        "total": 10_000,
        "no_address": 100,
        "opted_out": 500,
        "duplicates": 50,
        "reachable": 9_350,
    }

    # The click only marks it "getting ready": the sending is a background job.
    response = logged_in(owner).post(
        reverse("app:campaign_launch", args=[campaign.public_id]), {"when": "now"}
    )
    assert response.status_code == 302
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.PREPARING and not sms_server.numbers

    with django_capture_on_commit_callbacks(execute=True):
        from apps.campaigns.tasks import prepare_campaign

        prepare_campaign.delay(campaign.pk)

    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.DONE
    assert campaign.recipients_count == 10_000
    assert campaign.skipped_count == 650  # 500 opted out + 100 no number + 50 duplicates
    assert campaign.sent_count == 9_350 == len(sms_server.numbers) == len(set(sms_server.numbers))
    assert campaign.failed_count == 0 and campaign.progress == 100
    sent = {"+" + n for n in sms_server.numbers}
    assert not sent & opted_out_numbers
    assert CampaignRecipient.objects.filter(campaign=campaign, skip_reason="opted_out").count() == 500
    assert CampaignRecipient.objects.filter(campaign=campaign, skip_reason="no_address").count() == 100
    assert CampaignRecipient.objects.filter(campaign=campaign, skip_reason="duplicate").count() == 50
    # one text to 100 numbers per call, and never more than the speed allows per batch
    send_calls = [data for endpoint, data in sms_server.calls if endpoint == "send"]
    assert len(send_calls) == 94 and all(len(c["contacts"].split(",")) <= 100 for c in send_calls)
    # the creator hears it is done
    assert owner.notifications.filter(kind="campaign").exists()

    # Delivery reports arrive by polling; totals are counted again from the rows.
    while services.poll_sms_reports():
        pass
    campaign.refresh_from_db()
    assert campaign.delivered_count == 9_350 and campaign.sent_count == 9_350


def test_campaigns_run_on_their_own_queue():
    from apps.campaigns import tasks

    routes = settings.CELERY_TASK_ROUTES
    assert routes["apps.campaigns.tasks.*"]["queue"] == "campaigns"
    assert routes["apps.inbox.tasks.deliver_message"]["queue"] == "outbound"  # live chat replies elsewhere
    assert tasks.send_campaign_batch.name.startswith("apps.campaigns.tasks.")


def test_speed_limit_sends_one_batch_then_waits(
    company, owner, sms, sms_server, django_capture_on_commit_callbacks, monkeypatch
):
    Contact.objects.bulk_create(
        Contact(company=company, full_name=f"C{i}", mobile=f"+88018{i:08d}") for i in range(250)
    )
    queued = []
    monkeypatch.setattr(services, "_queue_batch", lambda campaign_id, delay=0: queued.append(delay))
    campaign = make_campaign(company, sms, owner, rate_per_minute=100)
    campaign.status = Campaign.Status.PREPARING
    campaign.save()
    services.prepare(campaign.pk)
    assert queued == [0]
    assert services.send_batch(campaign.pk) == "more"
    assert len(sms_server.numbers) == 100
    assert queued[-1] > 50  # the next 100 wait for the rest of the minute
    campaign.refresh_from_db()
    assert campaign.sent_count == 100 and campaign.status == Campaign.Status.RUNNING


def test_gateway_refusal_fails_that_group_and_no_balance_pauses(
    company, owner, sms, sms_server, django_capture_on_commit_callbacks
):
    Contact.objects.bulk_create(
        Contact(company=company, full_name=f"C{i}", mobile=f"+88019{i:08d}") for i in range(150)
    )
    sms_server.refuse = {"8801900000005"}  # the first call (100 numbers) is refused
    campaign = make_campaign(company, sms, owner)
    run(django_capture_on_commit_callbacks, services.launch, campaign, by=owner)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.DONE
    assert (campaign.failed_count, campaign.sent_count) == (100, 50)

    # No balance: the campaign pauses itself and keeps the rest waiting.
    channel_http.transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"code": "445040", "message": "low balance"})
    )
    second = make_campaign(company, sms, owner, name="Second")
    run(django_capture_on_commit_callbacks, services.launch, second, by=owner)
    second.refresh_from_db()
    assert second.status == Campaign.Status.PAUSED and second.error
    assert second.recipients.filter(status="pending").count() == 150
    assert owner.notifications.filter(title__contains="paused").exists()


def test_a_no_holds_for_the_number_whichever_contact_has_it(
    company, owner, sms, sms_server, django_capture_on_commit_callbacks
):
    # The same phone is on two contact records; only the later one said no (with the link).
    first = Contact.objects.create(company=company, full_name="K. Ahmed", mobile="+8801711222333")
    later = Contact.objects.create(company=company, full_name="Karim Ahmed", mobile="+8801711222333")
    OptOut.objects.create(company=company, contact=later, channel_type="sms", reason=OptOut.Reason.LINK)
    Contact.objects.create(company=company, full_name="Other", mobile="+8801711222444")
    campaign = make_campaign(company, sms, owner)
    assert services.estimate(campaign) == {
        "total": 3,
        "no_address": 0,
        "opted_out": 2,
        "duplicates": 0,
        "reachable": 1,
    }
    run(django_capture_on_commit_callbacks, services.launch, campaign, by=owner)
    assert sms_server.numbers == ["8801711222444"]
    skipped = CampaignRecipient.objects.get(campaign=campaign, contact=first)
    assert skipped.status == "skipped" and skipped.skip_reason == "opted_out"
    # an email "no" does not stop SMS
    Contact.objects.filter(pk=later.pk).update(opted_out=[])
    OptOut.objects.filter(contact=later).update(channel_type="email")
    assert services.estimate(make_campaign(company, sms, owner))["reachable"] == 2


def test_email_campaign_is_personal_and_has_the_one_click_unsubscribe_header(
    company, owner, features, monkeypatch, django_capture_on_commit_callbacks
):
    from django.core import mail
    from django.core.mail import get_connection

    from apps.channels.adapters.email import EmailAdapter

    logins = []

    def local_smtp(self):  # the company's SMTP server, kept in memory
        connection = get_connection("django.core.mail.backends.locmem.EmailBackend")
        connection.open = lambda: logins.append(1)
        return connection

    monkeypatch.setattr(EmailAdapter, "_smtp", local_smtp)
    news = channel_services.create_channel(
        company,
        channel_type="email",
        name="News",
        credentials={"from_email": "news@alpha.test"},
        settings={},
        by=owner,
    )
    Contact.objects.create(company=company, full_name="Mina Rahman", email="mina@example.com")
    Contact.objects.create(company=company, full_name="Mina again", email=" MINA@example.com")  # same inbox
    Contact.objects.create(company=company, full_name="Jamal", email="jamal@example.com")
    Contact.objects.create(company=company, full_name="No email")
    campaign = make_campaign(company, news, owner, subject="News for {first_name}", body="Hello {name}!")
    assert services.estimate(campaign) == {
        "total": 4,
        "no_address": 1,
        "opted_out": 0,
        "duplicates": 1,
        "reachable": 2,
    }
    run(django_capture_on_commit_callbacks, services.launch, campaign, by=owner)

    campaign.refresh_from_db()
    assert campaign.sent_count == 2 and campaign.skipped_count == 2 and len(logins) == 1  # one login a batch
    sent = {m.to[0]: m for m in mail.outbox}
    assert set(sent) == {"mina@example.com", "jamal@example.com"}
    mina = sent["mina@example.com"]
    recipient = campaign.recipients.get(address="mina@example.com", status="sent")
    link = f"{settings.SITE_URL}{reverse('public:unsubscribe', args=[recipient.short_id])}"
    assert mina.subject == "News for Mina" and "Hello Mina Rahman!" in mina.body
    assert mina.extra_headers["List-Unsubscribe"] == f"<{link}>"
    assert mina.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert (
        link in mina.alternatives[0][0] and recipient.provider_message_id == mina.extra_headers["Message-ID"]
    )


def test_whatsapp_template_campaign(company, owner, features, django_capture_on_commit_callbacks):
    from apps.channels.models import MessageTemplate

    calls = []

    def meta(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{len(calls)}"}]})

    channel_http.transport = httpx.MockTransport(meta)
    try:
        whatsapp = channel_services.create_channel(
            company,
            channel_type="whatsapp",
            name="WhatsApp",
            external_id="111",
            credentials={"waba_id": "waba", "access_token": "tok"},
            settings={},
            by=owner,
        )
        offer = MessageTemplate.objects.create(
            company=company,
            channel_account=whatsapp,
            name="eid_offer",
            language="bn",
            status="approved",
            body="Hi {{1}}, {{2}}",
        )
        Contact.objects.create(company=company, full_name="Nadia Islam", mobile="+8801711000009")
        campaign = make_campaign(
            company, whatsapp, owner, body="", template=offer, template_variables=["{first_name}", "20% off"]
        )
        run(django_capture_on_commit_callbacks, services.launch, campaign, by=owner)
    finally:
        channel_http.transport = None

    campaign.refresh_from_db()
    assert campaign.sent_count == 1 and campaign.recipients.get().provider_message_id == "wamid.1"
    (body,) = calls
    assert body["to"] == "8801711000009" and body["type"] == "template"
    assert body["template"]["name"] == "eid_offer" and body["template"]["language"] == {"code": "bn"}
    assert body["template"]["components"][0]["parameters"] == [
        {"type": "text", "text": "Nadia"},
        {"type": "text", "text": "20% off"},
    ]


def test_audience_by_tag_and_personal_text_with_unsubscribe_link(
    company, owner, sms, sms_server, django_capture_on_commit_callbacks
):
    vip = Tag.objects.create(company=company, name="VIP")
    rahim = Contact.objects.create(company=company, full_name="Rahim Uddin", mobile="+8801711000001")
    Contact.objects.create(company=company, full_name="Not tagged", mobile="+8801711000002")
    rahim.tags.add(vip)
    campaign = make_campaign(
        company,
        sms,
        owner,
        audience=Campaign.Audience.TAG,
        tag=vip,
        body="Hi {first_name}!",
        add_optout_link=True,
    )
    run(django_capture_on_commit_callbacks, services.launch, campaign, by=owner)
    sends = [data for endpoint, data in sms_server.calls if endpoint == "send"]
    assert len(sends) == 1 and sends[0]["contacts"] == "8801711000001"
    recipient = campaign.recipients.get()
    assert sends[0]["msg"].startswith("Hi Rahim!")
    assert reverse("public:unsubscribe", args=[recipient.short_id]) in sends[0]["msg"]


def test_scheduled_campaign_starts_when_due(
    company, owner, sms, sms_server, django_capture_on_commit_callbacks
):
    import datetime as dt

    from django.utils import timezone

    Contact.objects.create(company=company, full_name="A", mobile="+8801711000003")
    campaign = make_campaign(company, sms, owner)
    later = timezone.now() + dt.timedelta(hours=2)
    services.launch(campaign, by=owner, at=later)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.SCHEDULED
    assert run(django_capture_on_commit_callbacks, services.start_due) == 0
    assert run(django_capture_on_commit_callbacks, services.start_due, later + dt.timedelta(seconds=1)) == 1
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.DONE and campaign.sent_count == 1


def test_test_send_goes_to_one_number_only(company, owner, sms, sms_server):
    Contact.objects.create(company=company, full_name="A", mobile="+8801711000004")
    campaign = make_campaign(company, sms, owner)
    response = logged_in(owner).post(
        reverse("app:campaign_test", args=[campaign.public_id]), {"address": "01712345678"}
    )
    assert response.status_code == 302
    assert sms_server.numbers == ["8801712345678"]
    assert not campaign.recipients.exists()


# --- Opt-out: STOP keyword and unsubscribe link -------------------------------------------------------
def test_stop_keyword_opts_out_and_the_next_campaign_skips_them(company, owner, features):
    telegram = channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:x"},
        settings={},
        by=owner,
        external_id="bot-1",
    )
    message = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="55",
            name="Karim",
            provider_message_id="55:1",
            body="Hi",
        ),
    )
    contact = message.conversation.contact
    stop = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="55",
            name="Karim",
            provider_message_id="55:2",
            body="stop",
        ),
    )
    contact.refresh_from_db()
    assert contact.opted_out == ["telegram"]
    assert OptOut.objects.filter(contact=contact, channel_type="telegram", reason="keyword").exists()
    assert stop.conversation.events.filter(kind=ConversationEvent.Kind.OPT_OUT).exists()
    assert contact.activities.filter(data__event="opted_out").exists()

    inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="55",
            name="Karim",
            provider_message_id="55:3",
            body="START",
        ),
    )
    contact.refresh_from_db()
    assert contact.opted_out == [] and not OptOut.objects.exists()


def test_bangla_stop_word_counts():
    assert services.keyword("বন্ধ") == "stop"
    assert services.keyword("  Stop. ") == "stop"
    assert services.keyword("please stop calling") == ""  # only the whole message


def test_unsubscribe_link_asks_first_then_opts_out(
    company, owner, sms, sms_server, django_capture_on_commit_callbacks
):
    contact = Contact.objects.create(company=company, full_name="Rahim", mobile="+8801711000005")
    campaign = make_campaign(company, sms, owner)
    run(django_capture_on_commit_callbacks, services.launch, campaign, by=owner)
    recipient = campaign.recipients.get()
    url = reverse("public:unsubscribe", args=[recipient.short_id])
    client = Client(enforce_csrf_checks=True)

    page = client.get(url)  # a link preview or a mail scanner must not unsubscribe
    assert page.status_code == 200 and company.name in page.content.decode()
    assert not OptOut.objects.exists()

    done = client.post(url)  # one press, no form token needed (one-click from mail apps too)
    assert done.status_code == 200
    contact.refresh_from_db()
    assert contact.opted_out == ["sms"]
    assert OptOut.objects.get(contact=contact).reason == "link"
    campaign.refresh_from_db()
    assert campaign.optout_count == 1

    assert client.get(reverse("public:unsubscribe", args=["A" * 22])).status_code == 404
    assert client.get(reverse("public:unsubscribe", args=["not-a-code"])).status_code == 404


def test_one_click_unsubscribe_header_post(company, owner, features, django_capture_on_commit_callbacks):
    email = channel_services.create_channel(
        company,
        channel_type="email",
        name="News",
        credentials={},
        settings={"from_email": "news@alpha.test"},
        by=owner,
    )
    contact = Contact.objects.create(company=company, full_name="Mina", email="mina@example.com")
    campaign = make_campaign(company, email, owner, subject="News")
    recipient = CampaignRecipient.objects.create(
        company=company, campaign=campaign, contact=contact, address="mina@example.com", status="sent"
    )
    response = Client(enforce_csrf_checks=True).post(
        reverse("public:unsubscribe", args=[short_id(recipient.public_id)]), {"List-Unsubscribe": "One-Click"}
    )
    assert response.status_code == 200
    contact.refresh_from_db()
    assert contact.opted_out == ["email"]


def test_reply_after_a_campaign_is_counted_and_shown(company, owner, features):
    telegram = channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:x"},
        settings={},
        by=owner,
        external_id="bot-2",
    )
    first = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="66",
            name="Sumi",
            provider_message_id="66:1",
            body="Hi",
        ),
    )
    from django.utils import timezone

    campaign = make_campaign(company, telegram, owner)
    recipient = CampaignRecipient.objects.create(
        company=company,
        campaign=campaign,
        contact=first.conversation.contact,
        address="66",
        status="sent",
        sent_at=timezone.now(),
    )
    reply = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="66",
            name="Sumi",
            provider_message_id="66:2",
            body="Price?",
        ),
    )
    recipient.refresh_from_db()
    campaign.refresh_from_db()
    assert recipient.replied_at is not None and campaign.replied_count == 1
    assert reply.conversation.events.filter(kind=ConversationEvent.Kind.CAMPAIGN).exists()


# --- Pages ----------------------------------------------------------------------------------------------
def test_campaign_pages_and_permissions(company, owner, agent, sms, sms_server, features):
    client = logged_in(owner)
    assert client.get(reverse("app:campaigns")).status_code == 200
    assert client.get(reverse("app:campaign_create")).status_code == 200
    response = client.post(
        reverse("app:campaign_create"),
        {
            "name": "Winter",
            "channel_account": sms.pk,
            "audience": "all",
            "body": "Winter sale!",
            "rate_per_minute": 300,
            "add_optout_link": "on",
        },
    )
    campaign = Campaign.objects.get(name="Winter")
    assert response.status_code == 302 and campaign.status == Campaign.Status.DRAFT
    detail = client.get(reverse("app:campaign_detail", args=[campaign.public_id]))
    assert detail.status_code == 200 and "Winter sale!" in detail.content.decode()
    assert client.get(reverse("app:campaign_optouts")).status_code == 200
    rows = client.get(
        reverse("app:campaign_recipients", args=[campaign.public_id]),
        {"draw": 1, "start": 0, "length": 10},
        headers={"x-requested-with": "XMLHttpRequest"},
    )
    assert rows.status_code == 200

    # agents do not send campaigns
    assert logged_in(agent).get(reverse("app:campaigns")).status_code == 403


def test_without_the_plan_feature_campaigns_are_closed(company, owner, plan):
    plan.features = {"sms": True}
    plan.save()
    response = logged_in(owner).get(reverse("app:campaigns"))
    assert response.status_code == 403
    assert "not part of your plan" in response.content.decode()


def test_a_channel_used_by_campaigns_is_turned_off_not_deleted(company, owner, sms):
    make_campaign(company, sms, owner)
    client = logged_in(owner)
    response = client.post(reverse("app:settings_channel_delete", args=[sms.public_id]), follow=True)
    assert response.status_code == 200
    assert "Campaigns were sent from this channel" in response.content.decode()
    assert type(sms).objects.filter(pk=sms.pk).exists()
