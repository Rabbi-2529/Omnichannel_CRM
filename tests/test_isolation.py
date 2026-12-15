"""Cross-company isolation.

Every URL that takes an ID (or any other value that picks a row) MUST have a case below that
proves a user of company A cannot see or change company B's row through it: the answer must be
404 (never 403, which would tell that the row exists).

test_every_url_with_an_id_has_an_isolation_case fails as soon as someone adds such a URL
without adding a case here. That is on purpose: add the case, do not silence the test.
"""

import uuid

import pytest
from django.core.files.base import ContentFile
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from apps.accounts.models import User
from apps.crm.models import (
    Account,
    Activity,
    Contact,
    ContactIdentity,
    ContactImport,
    CustomField,
    Segment,
    Tag,
    Task,
)
from apps.notifications.models import Notification
from apps.notifications.services import notify
from apps.rbac.models import Role, Team

from .conftest import logged_in

# URLs whose value is a one-time secret token, not a row ID: they have their own tests in test_auth.py.
TOKEN_URLS = {
    "accounts:invite_accept",
    "accounts:password_reset_confirm",
}

# Public endpoints of the channels (Phase 5-6): no logged-in user; the value in the URL is a secret
# key, a signed link or a channel whose webhook secret is checked. Their own tests (wrong key, wrong
# secret, forged signature) are in tests/test_live_chat.py and tests/test_channels.py.
TOKEN_URLS |= {
    "widget:loader",
    "widget:frame",
    "widget:upload",
    "widget:file",
    "webhooks:telegram",
    "webhooks:meta_company",  # tests/test_meta_app.py
}

# Customer pages of Phases 7-8: the value is a long random token (rating) or the id of one
# recipient row (unsubscribe). Their own tests are in tests/test_helpdesk.py and tests/test_campaigns.py.
TOKEN_URLS |= {"public:csat", "public:unsubscribe"}

# Django's own admin is for platform staff only and can be switched off in production.
IGNORED_NAMESPACES = {"admin"}

# The root panel works across companies on purpose (root staff manage every company), so its URLs
# need no per-company case. Instead test_company_users_cannot_open_any_root_url proves that no
# company user, whatever their role, gets into any of them.
ROOT_NAMESPACE = "root:"


def _walk(patterns, namespace=""):
    for item in patterns:
        if isinstance(item, URLResolver):
            ns = item.namespace or ""
            if ns in IGNORED_NAMESPACES:
                continue
            yield from _walk(item.url_patterns, f"{namespace}{ns}:" if ns else namespace)
        elif isinstance(item, URLPattern) and item.name:
            yield f"{namespace}{item.name}", item


def urls_with_ids():
    found = set()
    for name, pattern in _walk(get_resolver().url_patterns):
        if pattern.pattern.regex.groups:  # path("<uuid:id>/") and re_path("(?P<id>...)") alike
            found.add(name)
    return found


# --- one case per URL: name -> test function(company A user, company B user) --------------------
def case_notification_open(user_a, user_b):
    theirs = notify(user_b, title="Company B only")
    response = logged_in(user_a).post(reverse("notifications:open", args=[theirs.public_id]))
    assert response.status_code == 404
    assert Notification.objects.get(pk=theirs.pk).read_at is None


def _refused(user_a, name, kwargs, method="get", data=None):
    client = logged_in(user_a)
    url = reverse(name, kwargs=kwargs)
    response = client.post(url, data or {}) if method == "post" else client.get(url)
    assert response.status_code == 404, (name, method, response.status_code)


# Users, roles and teams (company settings)
def case_user_edit(user_a, user_b):
    _refused(user_a, "app:settings_user_edit", {"user_id": user_b.public_id})
    _refused(user_a, "app:settings_user_edit", {"user_id": user_b.public_id}, "post", {"full_name": "Hacked"})
    user_b.refresh_from_db()
    assert user_b.full_name != "Hacked"


def case_user_status(user_a, user_b):
    _refused(
        user_a, "app:settings_user_status", {"user_id": user_b.public_id}, "post", {"action": "deactivate"}
    )
    user_b.refresh_from_db()
    assert user_b.status == User.Status.ACTIVE


def case_user_access(user_a, user_b):
    _refused(user_a, "app:settings_user_access", {"user_id": user_b.public_id}, "post", {"action": "reset"})


def _b_role(user_b):
    return Role.objects.create(company=user_b.company, name="B custom role", is_system=False)


def case_role_edit(user_a, user_b):
    role = _b_role(user_b)
    _refused(user_a, "app:settings_role_edit", {"role_id": role.public_id})
    _refused(user_a, "app:settings_role_edit", {"role_id": role.public_id}, "post", {"name": "Hacked"})
    role.refresh_from_db()
    assert role.name == "B custom role"


def case_role_delete(user_a, user_b):
    role = _b_role(user_b)
    _refused(user_a, "app:settings_role_delete", {"role_id": role.public_id}, "post")
    assert Role.objects.filter(pk=role.pk).exists()


def case_team_edit(user_a, user_b):
    team = Team.objects.create(company=user_b.company, name="B team")
    _refused(user_a, "app:settings_team_edit", {"team_id": team.public_id})
    _refused(user_a, "app:settings_team_edit", {"team_id": team.public_id}, "post", {"name": "Hacked"})
    team.refresh_from_db()
    assert team.name == "B team"


def case_team_delete(user_a, user_b):
    team = Team.objects.create(company=user_b.company, name="B team")
    _refused(user_a, "app:settings_team_delete", {"team_id": team.public_id}, "post")
    assert Team.objects.filter(pk=team.pk).exists()


# Contacts, accounts, tasks, imports
def _b_contact(user_b):
    return Contact.objects.create(company=user_b.company, full_name="B contact", mobile="+8801711000001")


def _b_account(user_b):
    return Account.objects.create(company=user_b.company, name="B account")


def case_contact_detail(user_a, user_b):
    _refused(user_a, "app:contact_detail", {"contact_id": _b_contact(user_b).public_id})


def case_contact_edit(user_a, user_b):
    contact = _b_contact(user_b)
    _refused(user_a, "app:contact_edit", {"contact_id": contact.public_id})
    _refused(user_a, "app:contact_edit", {"contact_id": contact.public_id}, "post", {"full_name": "Hacked"})
    contact.refresh_from_db()
    assert contact.full_name == "B contact"


def case_contact_delete(user_a, user_b):
    contact = _b_contact(user_b)
    _refused(user_a, "app:contact_delete", {"contact_id": contact.public_id}, "post")
    contact.refresh_from_db()
    assert contact.deleted_at is None


def case_contact_identity_add(user_a, user_b):
    contact = _b_contact(user_b)
    data = {"channel_type": "telegram", "external_id": "12345"}
    _refused(user_a, "app:contact_identity_add", {"contact_id": contact.public_id}, "post", data)
    assert not ContactIdentity.objects.filter(contact=contact).exists()


def case_contact_activity_add(user_a, user_b):
    contact = _b_contact(user_b)
    _refused(
        user_a,
        "app:contact_activity_add",
        {"contact_id": contact.public_id},
        "post",
        {"kind": "note", "body": "x"},
    )
    assert not Activity.objects.filter(contact=contact).exists()


def case_identity_delete(user_a, user_b):
    contact = _b_contact(user_b)
    identity = ContactIdentity.objects.create(
        company=user_b.company, contact=contact, channel_type="telegram", external_id="999"
    )
    _refused(user_a, "app:identity_delete", {"identity_id": identity.public_id}, "post")
    assert ContactIdentity.objects.filter(pk=identity.pk).exists()


def case_activity_delete(user_a, user_b):
    contact = _b_contact(user_b)
    activity = Activity.objects.create(company=user_b.company, contact=contact, kind="note", body="B note")
    _refused(user_a, "app:activity_delete", {"activity_id": activity.public_id}, "post")
    assert Activity.objects.filter(pk=activity.pk).exists()


def case_segment_delete(user_a, user_b):
    segment = Segment.objects.create(company=user_b.company, name="B view", filters={}, is_shared=True)
    _refused(user_a, "app:segment_delete", {"segment_id": segment.public_id}, "post")
    assert Segment.objects.filter(pk=segment.pk).exists()


def case_account_detail(user_a, user_b):
    _refused(user_a, "app:account_detail", {"account_id": _b_account(user_b).public_id})


def case_account_edit(user_a, user_b):
    account = _b_account(user_b)
    _refused(user_a, "app:account_edit", {"account_id": account.public_id})
    _refused(user_a, "app:account_edit", {"account_id": account.public_id}, "post", {"name": "Hacked"})
    account.refresh_from_db()
    assert account.name == "B account"


def case_account_delete(user_a, user_b):
    account = _b_account(user_b)
    _refused(user_a, "app:account_delete", {"account_id": account.public_id}, "post")
    assert Account.objects.filter(pk=account.pk).exists()


def case_account_activity_add(user_a, user_b):
    account = _b_account(user_b)
    _refused(
        user_a,
        "app:account_activity_add",
        {"account_id": account.public_id},
        "post",
        {"kind": "note", "body": "x"},
    )
    assert not Activity.objects.filter(account=account).exists()


def _b_task(user_b):
    return Task.objects.create(company=user_b.company, title="B task", assigned_to=user_b, created_by=user_b)


def case_task_detail(user_a, user_b):
    task = _b_task(user_b)
    _refused(user_a, "app:task_detail", {"task_id": task.public_id})
    _refused(
        user_a, "app:task_detail", {"task_id": task.public_id}, "post", {"title": "Hacked", "priority": "low"}
    )
    task.refresh_from_db()
    assert task.title == "B task"


def case_task_toggle(user_a, user_b):
    task = _b_task(user_b)
    _refused(user_a, "app:task_toggle", {"task_id": task.public_id}, "post", {"done": "1"})
    task.refresh_from_db()
    assert task.status == Task.Status.OPEN


def case_task_delete(user_a, user_b):
    task = _b_task(user_b)
    _refused(user_a, "app:task_delete", {"task_id": task.public_id}, "post")
    assert Task.objects.filter(pk=task.pk).exists()


def _b_import(user_b, **kwargs):
    record = ContactImport(company=user_b.company, original_name="b.csv", created_by=user_b, **kwargs)
    record.file.save("b.csv", ContentFile(b"Name,Phone\nB,01711000002\n"), save=False)
    record.headers = ["Name", "Phone"]
    record.save()
    return record


def case_contact_import(user_a, user_b):
    record = _b_import(user_b)
    _refused(user_a, "app:contact_import", {"import_id": record.public_id})
    _refused(
        user_a, "app:contact_import", {"import_id": record.public_id}, "post", {"duplicate_rule": "skip"}
    )
    record.refresh_from_db()
    assert record.status == ContactImport.Status.UPLOADED


def case_contact_import_errors(user_a, user_b):
    record = _b_import(user_b, status=ContactImport.Status.DONE)
    record.error_file.save("errors.csv", ContentFile(b"row,error\n"), save=True)
    _refused(user_a, "app:contact_import_errors", {"import_id": record.public_id})


def case_contact_import_cancel(user_a, user_b):
    record = _b_import(user_b)
    _refused(user_a, "app:contact_import_cancel", {"import_id": record.public_id}, "post")
    assert ContactImport.objects.filter(pk=record.pk).exists()


def case_tag_edit(user_a, user_b):
    tag = Tag.objects.create(company=user_b.company, name="B tag")
    _refused(user_a, "app:settings_tag_edit", {"tag_id": tag.public_id})
    _refused(
        user_a, "app:settings_tag_edit", {"tag_id": tag.public_id}, "post", {"name": "Hacked", "color": "red"}
    )
    tag.refresh_from_db()
    assert tag.name == "B tag"


def case_tag_delete(user_a, user_b):
    tag = Tag.objects.create(company=user_b.company, name="B tag")
    _refused(user_a, "app:settings_tag_delete", {"tag_id": tag.public_id}, "post")
    assert Tag.objects.filter(pk=tag.pk).exists()


def _b_field(user_b):
    return CustomField.objects.create(
        company=user_b.company, entity="contact", label="B field", key="b_field"
    )


def case_field_edit(user_a, user_b):
    field = _b_field(user_b)
    _refused(user_a, "app:settings_field_edit", {"field_id": field.public_id})
    _refused(user_a, "app:settings_field_edit", {"field_id": field.public_id}, "post", {"label": "Hacked"})
    field.refresh_from_db()
    assert field.label == "B field"


def case_field_delete(user_a, user_b):
    field = _b_field(user_b)
    _refused(user_a, "app:settings_field_delete", {"field_id": field.public_id}, "post")
    assert CustomField.objects.filter(pk=field.pk).exists()


# Inbox and channels (Phase 5-6)
def _b_conversation(user_b):
    from apps.channels.adapters.base import InboundMessage
    from apps.channels.models import ChannelAccount
    from apps.inbox.services import receive

    channel = ChannelAccount.objects.create(
        company=user_b.company, type="telegram", name="B bot", external_id=f"b-{uuid.uuid4().hex[:6]}"
    )
    message = receive(
        channel,
        InboundMessage(
            identity_type="telegram",
            external_user_id="77",
            name="B customer",
            provider_message_id="77:1",
            body="B secret",
        ),
    )
    return message.conversation, message


def _conversation_case(name, method="get", data=None):
    def case(user_a, user_b):
        conversation, _message = _b_conversation(user_b)
        _refused(user_a, name, {"conversation_id": conversation.public_id}, method, data)
        conversation.refresh_from_db()
        assert conversation.assigned_to_id is None and conversation.status == "open"
        assert conversation.messages.count() == 1

    return case


def case_inbox_retry(user_a, user_b):
    conversation, message = _b_conversation(user_b)
    _refused(
        user_a,
        "app:inbox_retry",
        {"conversation_id": conversation.public_id, "message_id": message.public_id},
        "post",
    )


def case_inbox_file(user_a, user_b):
    from apps.inbox.models import Attachment

    _conversation, message = _b_conversation(user_b)
    attachment = Attachment.objects.create(
        company=user_b.company,
        message=message,
        file=ContentFile(b"B file", name="b.txt"),
        mime_type="text/plain",
        size=6,
        original_name="b.txt",
    )
    _refused(user_a, "app:inbox_file", {"attachment_id": attachment.public_id})


def case_inbox_email_html(user_a, user_b):
    _conversation, message = _b_conversation(user_b)
    _refused(user_a, "app:inbox_email_html", {"message_id": message.public_id})


def case_canned(name, method="get"):
    def case(user_a, user_b):
        from apps.inbox.models import CannedResponse

        canned = CannedResponse.objects.create(
            company=user_b.company, shortcut="b-reply", title="B", body="B body", is_shared=True
        )
        _refused(user_a, name, {"canned_id": canned.public_id}, method)
        assert CannedResponse.objects.filter(pk=canned.pk, body="B body").exists()

    return case


def case_channel(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.channels.models import ChannelAccount

        channel = ChannelAccount.objects.create(
            company=user_b.company, type="sms", name="B sms", credentials={"api_key": "b-key"}
        )
        _refused(user_a, name, {"channel_id": channel.public_id}, method, data)
        channel.refresh_from_db()
        assert channel.name == "B sms" and channel.status == "connected"

    return case


def case_channel_create(user_a, user_b):
    from apps.channels.models import ChannelAccount

    _refused(user_a, "app:settings_channel_create", {"channel_type": "not-a-type"})
    before = ChannelAccount.objects.filter(company=user_b.company).count()
    logged_in(user_a).post(
        reverse("app:settings_channel_create", kwargs={"channel_type": "webchat"}), {"name": "A site"}
    )
    assert ChannelAccount.objects.filter(company=user_b.company).count() == before


# Phases 7-8: deals, tickets, campaigns, automation
def _b_deal(user_b):
    from apps.sales.services import create_deal

    return create_deal(user_b.company, data={"title": "B deal", "value": 100}, by=user_b)


def case_deal(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.sales.models import Deal

        deal = _b_deal(user_b)
        payload = data(deal) if callable(data) else data
        _refused(user_a, name, {"deal_id": deal.public_id}, method, payload)
        deal = Deal.objects.get(pk=deal.pk)  # still there
        assert deal.title == "B deal" and deal.status == "open" and deal.stage.kind == "open"
        assert not deal.items.exists() and not deal.activities.exclude(data__event="deal_created").exists()

    return case


def _lost_stage(deal):
    return {"stage": deal.pipeline.stages.get(kind="lost").public_id, "action": "won", "lost_reason": "x"}


def case_deal_item_delete(user_a, user_b):
    from apps.sales.models import DealItem
    from apps.sales.services import add_item

    item = add_item(_b_deal(user_b), name="B item", unit_price=5)
    _refused(user_a, "app:deal_item_delete", {"item_id": item.public_id}, "post")
    assert DealItem.objects.filter(pk=item.pk).exists()


def case_from_conversation(name):
    def case(user_a, user_b):
        from apps.sales.models import Deal
        from apps.tickets.models import Ticket

        conversation, _message = _b_conversation(user_b)
        _refused(user_a, name, {"conversation_id": conversation.public_id}, "post")
        assert not Deal.objects.exists() and not Ticket.objects.exists()

    return case


def case_pipeline(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.sales.models import Pipeline
        from apps.sales.services import create_pipeline

        pipeline = create_pipeline(user_b.company, "B pipe")
        _refused(user_a, name, {"pipeline_id": pipeline.public_id}, method, data)
        assert Pipeline.objects.get(pk=pipeline.pk).name == "B pipe"
        assert pipeline.stages.count() == 6

    return case


def case_stage(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.sales.models import Stage
        from apps.sales.services import create_pipeline

        stage = create_pipeline(user_b.company, "B pipe").stages.get(sort_order=1)
        _refused(user_a, name, {"stage_id": stage.public_id}, method, data)
        stage_now = Stage.objects.get(pk=stage.pk)
        assert (stage_now.name, stage_now.sort_order) == (stage.name, 1)

    return case


def case_product(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.sales.models import Product

        product = Product.objects.create(company=user_b.company, name="B product", price=10)
        _refused(user_a, name, {"product_id": product.public_id}, method, data)
        assert Product.objects.get(pk=product.pk).name == "B product"

    return case


def _b_ticket(user_b):
    from apps.tickets.services import create_ticket

    return create_ticket(user_b.company, data={"subject": "B ticket"}, by=user_b)


def case_ticket(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.tickets.models import Ticket

        ticket = _b_ticket(user_b)
        _refused(user_a, name, {"ticket_id": ticket.public_id}, method, data)
        ticket = Ticket.objects.get(pk=ticket.pk)
        assert ticket.subject == "B ticket" and ticket.status == "open" and ticket.priority == "normal"
        assert not Activity.objects.filter(ticket=ticket).exclude(data__event="ticket_created").exists()

    return case


def case_category(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.tickets.models import TicketCategory

        category = TicketCategory.objects.create(company=user_b.company, name="B category")
        _refused(user_a, name, {"category_id": category.public_id}, method, data)
        assert TicketCategory.objects.get(pk=category.pk).name == "B category"

    return case


def case_sla(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.tickets.models import SlaPolicy

        policy = SlaPolicy.objects.create(company=user_b.company, name="B policy", targets={})
        _refused(user_a, name, {"policy_id": policy.public_id}, method, data)
        assert SlaPolicy.objects.get(pk=policy.pk).name == "B policy"

    return case


def _b_campaign(user_b):
    from apps.campaigns.models import Campaign
    from apps.channels.models import ChannelAccount

    channel = ChannelAccount.objects.create(
        company=user_b.company, type="sms", name="B sms", credentials={"api_key": "b-key"}
    )
    return Campaign.objects.create(
        company=user_b.company, name="B campaign", channel_account=channel, body="Hi"
    )


def case_campaign(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.campaigns.models import Campaign

        campaign = _b_campaign(user_b)
        _refused(user_a, name, {"campaign_id": campaign.public_id}, method, data)
        campaign = Campaign.objects.get(pk=campaign.pk)
        assert (
            campaign.name == "B campaign" and campaign.status == "draft" and not campaign.recipients.exists()
        )
        assert Campaign.objects.count() == 1  # no copy either

    return case


def case_optout_delete(user_a, user_b):
    from apps.campaigns.models import OptOut
    from apps.campaigns.services import opt_out

    contact = _b_contact(user_b)
    opt_out(contact, "sms", reason=OptOut.Reason.MANUAL, by=user_b)
    optout = OptOut.objects.get(contact=contact)
    _refused(user_a, "app:campaign_optout_delete", {"optout_id": optout.public_id}, "post")
    assert OptOut.objects.filter(pk=optout.pk).exists()


def case_contact_optout(user_a, user_b):
    from apps.campaigns.models import OptOut

    contact = _b_contact(user_b)
    _refused(user_a, "app:contact_optout", {"contact_id": contact.public_id}, "post", {"channel": "sms"})
    assert not OptOut.objects.exists()


def case_rule(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.automation.models import AutomationRule

        rule = AutomationRule.objects.create(
            company=user_b.company, name="B rule", trigger="message_received", actions=[{"type": "resolve"}]
        )
        _refused(user_a, name, {"rule_id": rule.public_id}, method, data)
        rule = AutomationRule.objects.get(pk=rule.pk)
        assert rule.name == "B rule" and rule.is_active

    return case


def case_invoice(name, method="get", data=None):
    """Billing pages need settings.billing (the owner), so company A's owner tries B's invoice."""

    def case(user_a, user_b):
        from apps.billing import services as billing
        from apps.billing.models import Invoice, Payment

        invoice = billing.create_invoice(user_b.company, user_b.company.plan, 1)
        owner_a = user_a.company.users.get(is_owner=True)
        _refused(owner_a, name, {"invoice_id": invoice.public_id}, method, data)
        invoice = Invoice.objects.get(pk=invoice.pk)
        assert invoice.status == Invoice.Status.OPEN and not Payment.objects.exists()

    return case


# --- Phase 11: the public API (company A's key asks for company B's rows) and its settings pages ---
# The example scripts' URL takes a file name, not a row: only two fixed names are served.
TOKEN_URLS |= {"api:example"}

# --- Phase 12: the help guides' URL takes a guide name (agent, admin, root), not a row of any
# company; who may read which guide is tested in tests/test_pilot.py.
TOKEN_URLS |= {"help:guide"}


def _api_refused(user_a, name, obj, method="get", data=None):
    import json

    from django.test import Client

    from apps.api import keys as api_keys
    from apps.api.catalog import SCOPES
    from apps.api.models import ApiKey

    full, prefix, digest = api_keys.new_key()  # a key made by the test (test value only)
    ApiKey.objects.create(
        company=user_a.company, name="A key", prefix=prefix, key_hash=digest, scopes=list(SCOPES)
    )
    client = Client(HTTP_AUTHORIZATION=f"Bearer {full}")
    target = reverse(name, kwargs={"id": obj.public_id})
    if method == "get":
        response = client.get(target)
    elif method == "delete":
        response = client.delete(target)
    else:
        response = client.patch(target, json.dumps(data or {}), content_type="application/json")
    assert response.status_code == 404, (name, method, response.status_code)
    assert response.json()["error"]["code"] == "not_found"


def case_api_contact(user_a, user_b):
    contact = _b_contact(user_b)
    _api_refused(user_a, "api:contact-detail", contact)
    _api_refused(user_a, "api:contact-detail", contact, "patch", {"full_name": "Hacked"})
    _api_refused(user_a, "api:contact-detail", contact, "delete")
    contact.refresh_from_db()
    assert contact.full_name == "B contact" and contact.deleted_at is None


def case_api_conversation(name):
    def case(user_a, user_b):
        conversation, _message = _b_conversation(user_b)
        _api_refused(user_a, name, conversation)

    return case


def case_api_message(user_a, user_b):
    _conversation, message = _b_conversation(user_b)
    _api_refused(user_a, "api:message-detail", message)


def case_api_deal(user_a, user_b):
    from apps.sales.models import Deal

    deal = _b_deal(user_b)
    _api_refused(user_a, "api:deal-detail", deal)
    _api_refused(user_a, "api:deal-detail", deal, "patch", {"title": "Hacked"})
    assert Deal.objects.get(pk=deal.pk).title == "B deal"


def case_api_ticket(user_a, user_b):
    from apps.tickets.models import Ticket

    ticket = _b_ticket(user_b)
    _api_refused(user_a, "api:ticket-detail", ticket)
    _api_refused(user_a, "api:ticket-detail", ticket, "patch", {"status": "closed"})
    assert Ticket.objects.get(pk=ticket.pk).status == "open"


def case_api_key_revoke(user_a, user_b):
    from apps.api.models import ApiKey

    key = ApiKey.objects.create(company=user_b.company, name="B key", prefix="bbbbbbbb", key_hash="0" * 64)
    _refused(user_a, "app:settings_api_revoke", {"key_id": key.public_id}, "post")
    assert ApiKey.objects.get(pk=key.pk).revoked_at is None


def _b_endpoint(user_b):
    from apps.api.models import WebhookEndpoint

    return WebhookEndpoint.objects.create(
        company=user_b.company, url="https://b.example/hook", events=["contact.created"]
    )


def case_webhook(name, method="get", data=None):
    def case(user_a, user_b):
        from apps.api.models import WebhookDelivery, WebhookEndpoint

        endpoint = _b_endpoint(user_b)
        secret = endpoint.secret
        _refused(user_a, name, {"endpoint_id": endpoint.public_id}, method, data)
        endpoint = WebhookEndpoint.objects.get(pk=endpoint.pk)  # still there, unchanged
        assert endpoint.url == "https://b.example/hook" and endpoint.is_active and endpoint.secret == secret
        assert not WebhookDelivery.objects.exists()

    return case


def case_webhook_delivery(name, method="get"):
    def case(user_a, user_b):
        from apps.api.models import WebhookDelivery

        endpoint = _b_endpoint(user_b)
        delivery = WebhookDelivery.objects.create(
            company=user_b.company, endpoint=endpoint, event="contact.created", status="failed"
        )
        _refused(user_a, name, {"delivery_id": delivery.public_id}, method)
        assert WebhookDelivery.objects.count() == 1

    return case


def case_data_export_download(user_a, user_b):
    from django.core.files.base import ContentFile

    from apps.ops.models import DataExport

    export = DataExport.objects.create(company=user_b.company, status=DataExport.Status.READY)
    export.file.save("b.zip", ContentFile(b"PK B's data"))
    owner_a = user_a.company.users.get(is_owner=True)  # admins may not export by default; the owner may
    _refused(owner_a, "app:settings_data_download", {"export_id": export.public_id})
    assert DataExport.objects.get(pk=export.pk).downloads == 0


ISOLATION_CASES = {
    "api:contact-detail": case_api_contact,
    "app:settings_data_download": case_data_export_download,
    "api:conversation-detail": case_api_conversation("api:conversation-detail"),
    "api:conversation-messages": case_api_conversation("api:conversation-messages"),
    "api:message-detail": case_api_message,
    "api:deal-detail": case_api_deal,
    "api:ticket-detail": case_api_ticket,
    "app:settings_api_revoke": case_api_key_revoke,
    "app:settings_webhook": case_webhook("app:settings_webhook"),
    "app:settings_webhook_edit": case_webhook(
        "app:settings_webhook_edit", "post", {"url": "https://a.example/x", "events": ["contact.created"]}
    ),
    "app:settings_webhook_secret": case_webhook("app:settings_webhook_secret", "post", {"rotate": "1"}),
    "app:settings_webhook_toggle": case_webhook("app:settings_webhook_toggle", "post"),
    "app:settings_webhook_test": case_webhook("app:settings_webhook_test", "post"),
    "app:settings_webhook_delete": case_webhook("app:settings_webhook_delete", "post"),
    "app:settings_webhook_delivery": case_webhook_delivery("app:settings_webhook_delivery"),
    "app:settings_webhook_resend": case_webhook_delivery("app:settings_webhook_resend", "post"),
    "app:billing_invoice": case_invoice("app:billing_invoice"),
    "app:billing_invoice_pdf": case_invoice("app:billing_invoice_pdf"),
    "app:billing_pay": case_invoice("app:billing_pay", "post", {"gateway": "bkash"}),
    "app:billing_confirm": case_invoice("app:billing_confirm", "post"),
    "app:billing_invoice_cancel": case_invoice("app:billing_invoice_cancel", "post"),
    "app:deal_detail": case_deal("app:deal_detail"),
    "app:deal_edit": case_deal("app:deal_edit", "post", {"title": "Hacked", "stage": ""}),
    "app:deal_move": case_deal("app:deal_move", "post", _lost_stage),
    "app:deal_close": case_deal("app:deal_close", "post", _lost_stage),
    "app:deal_delete": case_deal("app:deal_delete", "post"),
    "app:deal_activity_add": case_deal("app:deal_activity_add", "post", {"kind": "note", "body": "x"}),
    "app:deal_item_add": case_deal(
        "app:deal_item_add", "post", {"name": "x", "quantity": "1", "unit_price": "5"}
    ),
    "app:deal_item_delete": case_deal_item_delete,
    "app:deal_from_conversation": case_from_conversation("app:deal_from_conversation"),
    "app:ticket_from_conversation": case_from_conversation("app:ticket_from_conversation"),
    "app:settings_pipeline": case_pipeline("app:settings_pipeline", "post", {"name": "Hacked"}),
    "app:settings_pipeline_delete": case_pipeline("app:settings_pipeline_delete", "post"),
    "app:settings_stage_add": case_pipeline(
        "app:settings_stage_add", "post", {"name": "x", "probability": "5"}
    ),
    "app:settings_stage_edit": case_stage(
        "app:settings_stage_edit", "post", {"name": "Hacked", "probability": "5"}
    ),
    "app:settings_stage_move": case_stage("app:settings_stage_move", "post", {"direction": "up"}),
    "app:settings_stage_delete": case_stage("app:settings_stage_delete", "post"),
    "app:settings_product": case_product("app:settings_product", "post", {"name": "Hacked", "price": "1"}),
    "app:settings_product_delete": case_product("app:settings_product_delete", "post"),
    "app:ticket_detail": case_ticket("app:ticket_detail"),
    "app:ticket_edit": case_ticket("app:ticket_edit", "post", {"subject": "Hacked", "priority": "urgent"}),
    "app:ticket_update": case_ticket("app:ticket_update", "post", {"field": "status", "value": "resolved"}),
    "app:ticket_activity_add": case_ticket("app:ticket_activity_add", "post", {"kind": "note", "body": "x"}),
    "app:ticket_delete": case_ticket("app:ticket_delete", "post"),
    "app:settings_category": case_category("app:settings_category", "post", {"name": "Hacked"}),
    "app:settings_category_delete": case_category("app:settings_category_delete", "post"),
    "app:settings_sla": case_sla("app:settings_sla", "post", {"name": "Hacked"}),
    "app:settings_sla_delete": case_sla("app:settings_sla_delete", "post"),
    "app:campaign_detail": case_campaign("app:campaign_detail"),
    "app:campaign_edit": case_campaign("app:campaign_edit", "post", {"name": "Hacked"}),
    "app:campaign_recipients": case_campaign("app:campaign_recipients"),
    "app:campaign_launch": case_campaign("app:campaign_launch", "post", {"when": "now"}),
    "app:campaign_action": case_campaign("app:campaign_action", "post", {"action": "cancel"}),
    "app:campaign_test": case_campaign("app:campaign_test", "post", {"address": "01711000000"}),
    "app:campaign_copy": case_campaign("app:campaign_copy", "post"),
    "app:campaign_delete": case_campaign("app:campaign_delete", "post"),
    "app:campaign_optout_delete": case_optout_delete,
    "app:contact_optout": case_contact_optout,
    "app:automation_rule": case_rule(
        "app:automation_rule", "post", {"name": "Hacked", "trigger": "message_received"}
    ),
    "app:automation_rule_toggle": case_rule("app:automation_rule_toggle", "post"),
    "app:automation_rule_move": case_rule("app:automation_rule_move", "post", {"direction": "up"}),
    "app:automation_rule_delete": case_rule("app:automation_rule_delete", "post"),
    "app:inbox_conversation": _conversation_case("app:inbox_conversation"),
    "app:inbox_messages": _conversation_case("app:inbox_messages"),
    "app:inbox_header": _conversation_case("app:inbox_header"),
    "app:inbox_side": _conversation_case("app:inbox_side"),
    "app:inbox_composer": _conversation_case("app:inbox_composer"),
    "app:inbox_send": _conversation_case("app:inbox_send", "post", {"body": "hacked"}),
    "app:inbox_note": _conversation_case("app:inbox_note", "post", {"body": "hacked"}),
    "app:inbox_assign": _conversation_case("app:inbox_assign", "post", {"user": "me"}),
    "app:inbox_team": _conversation_case("app:inbox_team", "post", {"team": ""}),
    "app:inbox_status": _conversation_case("app:inbox_status", "post", {"status": "resolved"}),
    "app:inbox_priority": _conversation_case("app:inbox_priority", "post", {"priority": "urgent"}),
    "app:inbox_tags": _conversation_case("app:inbox_tags", "post", {"tags": []}),
    "app:inbox_unread": _conversation_case("app:inbox_unread", "post"),
    "app:inbox_retry": case_inbox_retry,
    "app:inbox_file": case_inbox_file,
    "app:inbox_email_html": case_inbox_email_html,
    "app:settings_canned_edit": case_canned("app:settings_canned_edit"),
    "app:settings_canned_delete": case_canned("app:settings_canned_delete", "post"),
    "app:settings_channel": case_channel("app:settings_channel"),
    "app:settings_channel_test": case_channel("app:settings_channel_test", "post"),
    "app:settings_channel_toggle": case_channel("app:settings_channel_toggle", "post", {"enable": "0"}),
    "app:settings_channel_delete": case_channel("app:settings_channel_delete", "post"),
    "app:settings_channel_sync": case_channel("app:settings_channel_sync", "post"),
    "app:settings_channel_balance": case_channel("app:settings_channel_balance", "post"),
    "app:settings_channel_create": case_channel_create,
    "notifications:open": case_notification_open,
    "app:settings_user_edit": case_user_edit,
    "app:settings_user_status": case_user_status,
    "app:settings_user_access": case_user_access,
    "app:settings_role_edit": case_role_edit,
    "app:settings_role_delete": case_role_delete,
    "app:settings_team_edit": case_team_edit,
    "app:settings_team_delete": case_team_delete,
    "app:contact_detail": case_contact_detail,
    "app:contact_edit": case_contact_edit,
    "app:contact_delete": case_contact_delete,
    "app:contact_identity_add": case_contact_identity_add,
    "app:contact_activity_add": case_contact_activity_add,
    "app:identity_delete": case_identity_delete,
    "app:activity_delete": case_activity_delete,
    "app:segment_delete": case_segment_delete,
    "app:account_detail": case_account_detail,
    "app:account_edit": case_account_edit,
    "app:account_delete": case_account_delete,
    "app:account_activity_add": case_account_activity_add,
    "app:task_detail": case_task_detail,
    "app:task_toggle": case_task_toggle,
    "app:task_delete": case_task_delete,
    "app:contact_import": case_contact_import,
    "app:contact_import_errors": case_contact_import_errors,
    "app:contact_import_cancel": case_contact_import_cancel,
    "app:settings_tag_edit": case_tag_edit,
    "app:settings_tag_delete": case_tag_delete,
    "app:settings_field_edit": case_field_edit,
    "app:settings_field_delete": case_field_delete,
}


def test_every_url_with_an_id_has_an_isolation_case():
    company_urls = {name for name in urls_with_ids() if not name.startswith(ROOT_NAMESPACE)}
    missing = company_urls - set(ISOLATION_CASES) - TOKEN_URLS
    assert not missing, (
        f"These URLs take an ID but have no cross-company case in tests/test_isolation.py: {sorted(missing)}"
    )


def test_no_stale_cases():
    assert set(ISOLATION_CASES) <= urls_with_ids()


@pytest.mark.parametrize("name", sorted(ISOLATION_CASES))
def test_isolation(name, company, other_company, make_user, plan):
    from apps.companies.models import FEATURES

    plan.features = dict.fromkeys(FEATURES, True)  # so the answer is 404, not "not in your plan"
    plan.max_channels = 10
    plan.save()
    ISOLATION_CASES[name](make_user(company, "admin"), make_user(other_company, "agent"))


def test_same_company_colleague_cannot_open_my_notification(company, make_user):
    mine = notify(make_user(company, "agent"), title="Mine")
    colleague = make_user(company, "admin")
    response = logged_in(colleague).post(reverse("notifications:open", args=[mine.public_id]))
    assert response.status_code == 404


def root_urls():
    """Every root panel URL, filled with made-up values."""
    for name, pattern in _walk(get_resolver().url_patterns):
        if not name.startswith(ROOT_NAMESPACE):
            continue
        kwargs = {}
        for arg, converter in pattern.pattern.converters.items():
            kwargs[arg] = uuid.uuid4() if type(converter).__name__ == "UUIDConverter" else "x"
        yield name, reverse(name, kwargs=kwargs)


def test_root_panel_has_urls():
    assert len(list(root_urls())) > 20


@pytest.mark.parametrize("role_key", ["owner", "admin", "agent"])
def test_company_users_cannot_open_any_root_url(company, make_user, role_key):
    user = company.users.get(is_owner=True) if role_key == "owner" else make_user(company, role_key)
    client = logged_in(user)
    for name, url in root_urls():
        assert client.get(url).status_code == 403, name
        assert client.post(url).status_code == 403, name
