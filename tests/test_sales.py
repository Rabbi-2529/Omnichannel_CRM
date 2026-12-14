"""Sales pipeline (Phase 7): pipelines, the deals board, moving and closing deals, products.

Done when: stage changes appear in the timeline (and the board updates live by deals.changed).
"""

from decimal import Decimal

import pytest
from django.urls import reverse

from apps.channels import services as channel_services
from apps.channels.adapters.base import InboundMessage
from apps.crm.models import Activity, Contact
from apps.inbox import services as inbox
from apps.inbox.models import ConversationEvent
from apps.sales import services
from apps.sales.models import Deal, Pipeline, Stage

from .conftest import logged_in

XHR = {"x-requested-with": "XMLHttpRequest"}


@pytest.fixture
def features(plan):
    plan.features = {"sales": True, "telegram": True}
    plan.max_channels = 10
    plan.save()
    return plan


@pytest.fixture
def pushed(monkeypatch):
    events = []
    monkeypatch.setattr(
        services, "push_to_company", lambda company_id, event, data=None, **kw: events.append((event, data))
    )
    return events


def test_first_visit_makes_a_pipeline_with_default_stages(company, owner, features):
    response = logged_in(owner).get(reverse("app:deals"))
    assert response.status_code == 200
    pipeline = Pipeline.objects.get(company=company)
    assert pipeline.is_default
    assert list(pipeline.stages.order_by("sort_order").values_list("name", "kind")) == [
        ("New", "open"),
        ("Qualified", "open"),
        ("Proposal sent", "open"),
        ("Negotiation", "open"),
        ("Won", "won"),
        ("Lost", "lost"),
    ]
    page = response.content.decode()
    assert "kanban" in page and "Proposal sent" in page
    # a second visit does not add another one
    logged_in(owner).get(reverse("app:deals"))
    assert Pipeline.objects.filter(company=company).count() == 1


def test_drag_to_another_stage_is_in_the_timeline_and_pushed_live(company, owner, features, pushed):
    contact = Contact.objects.create(company=company, full_name="Rahim Traders")
    deal = services.create_deal(
        company, data={"title": "500 chairs", "value": 75000, "contact": contact}, by=owner
    )
    proposal = deal.pipeline.stages.get(name="Proposal sent")
    pushed.clear()

    response = logged_in(owner).post(
        reverse("app:deal_move", args=[deal.public_id]), {"stage": proposal.public_id}, headers=XHR
    )
    assert response.json() == {"ok": True, "stage": str(proposal.public_id)}
    deal.refresh_from_db()
    assert deal.stage == proposal and deal.status == "open"
    event = Activity.objects.get(deal=deal, data__event="deal_stage")
    assert (event.data["old"], event.data["new"]) == ("New", "Proposal sent")
    assert event.contact == contact  # the contact's timeline shows it too
    assert (
        "deals.changed",
        {
            "id": str(deal.public_id),
            "pipeline": str(deal.pipeline.public_id),
            "contact": str(contact.public_id),
        },
    ) in pushed

    page = logged_in(owner).get(reverse("app:deal_detail", args=[deal.public_id])).content.decode()
    assert "500 chairs: New → Proposal sent" in page

    # a stage of another pipeline is refused
    other = services.create_pipeline(company, "Wholesale")
    response = logged_in(owner).post(
        reverse("app:deal_move", args=[deal.public_id]),
        {"stage": other.stages.first().public_id},
        headers=XHR,
    )
    assert response.status_code == 400


def test_won_lost_and_open_again(company, owner, features):
    deal = services.create_deal(company, data={"title": "Website", "value": 50000}, by=owner)
    client = logged_in(owner)
    client.post(reverse("app:deal_close", args=[deal.public_id]), {"action": "won"})
    deal.refresh_from_db()
    assert deal.status == "won" and deal.stage.kind == "won" and deal.closed_at
    assert Activity.objects.filter(deal=deal, data__event="deal_won").exists()

    client.post(reverse("app:deal_close", args=[deal.public_id]), {"action": "reopen"})
    deal.refresh_from_db()
    assert deal.status == "open" and deal.closed_at is None

    lost = deal.pipeline.stages.get(kind="lost")
    client.post(
        reverse("app:deal_move", args=[deal.public_id]),
        {"stage": lost.public_id, "lost_reason": "Too expensive"},
    )
    deal.refresh_from_db()
    assert deal.status == "lost" and deal.lost_reason == "Too expensive"
    assert services.lost_reasons(company) == ["Too expensive"]


def test_products_make_the_value(company, owner, features):
    deal = services.create_deal(company, data={"title": "Laptops", "value": 1}, by=owner)
    client = logged_in(owner)
    client.post(
        reverse("app:deal_item_add", args=[deal.public_id]),
        {"name": "Laptop", "quantity": "3", "unit_price": "65000"},
    )
    client.post(
        reverse("app:deal_item_add", args=[deal.public_id]),
        {"name": "Bag", "quantity": "3", "unit_price": "1500.50"},
    )
    deal.refresh_from_db()
    assert deal.value == Decimal("199501.50")
    item = deal.items.get(name="Bag")
    client.post(reverse("app:deal_item_delete", args=[item.public_id]))
    deal.refresh_from_db()
    assert deal.value == Decimal("195000.00")


def test_board_totals_and_weighted_forecast(company, owner, features):
    pipeline = services.default_pipeline(company)
    stages = {s.name: s for s in pipeline.stages.all()}
    services.create_deal(company, data={"title": "A", "value": 1000, "stage": stages["New"]}, by=owner)  # 10%
    services.create_deal(
        company, data={"title": "B", "value": 2000, "stage": stages["Negotiation"]}, by=owner
    )  # 80%
    totals = services.pipeline_totals(pipeline, Deal.objects.filter(company=company))
    assert totals["open"] == 2 and totals["total"] == 3000
    assert totals["weighted"] == Decimal("1700.00")


def test_agents_see_only_their_own_deals(company, owner, agent, features):
    mine = services.create_deal(company, data={"title": "Mine"}, by=agent)
    theirs = services.create_deal(company, data={"title": "Theirs"}, by=owner)
    client = logged_in(agent)
    page = client.get(reverse("app:deals")).content.decode()
    assert "Mine" in page and "Theirs" not in page
    assert client.get(reverse("app:deal_detail", args=[mine.public_id])).status_code == 200
    assert client.get(reverse("app:deal_detail", args=[theirs.public_id])).status_code == 404
    # agents cannot give a deal to someone else
    client.post(
        reverse("app:deal_edit", args=[mine.public_id]),
        {"title": "Mine", "stage": mine.stage.public_id, "owner": owner.pk, "currency": "BDT", "value": "10"},
    )
    mine.refresh_from_db()
    assert mine.owner == agent


def test_one_click_deal_from_a_conversation(company, owner, agent, features):
    telegram = channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:A"},
        settings={},
        external_id="tg-s",
        by=owner,
    )
    message = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="3",
            name="Nadia",
            provider_message_id="3:1",
            body="Price for 50?",
        ),
    )
    conversation = message.conversation
    inbox.assign(conversation, agent, by=owner)
    response = logged_in(agent).post(
        reverse("app:deal_from_conversation", args=[conversation.public_id]), headers=XHR
    )
    data = response.json()
    deal = Deal.objects.get()
    assert data["ok"] and data["url"] == reverse("app:deal_detail", args=[deal.public_id])
    assert deal.contact == conversation.contact and deal.owner == agent and deal.conversation == conversation
    assert conversation.events.filter(kind=ConversationEvent.Kind.DEAL).exists()
    side = logged_in(agent).get(reverse("app:inbox_side", args=[conversation.public_id])).content.decode()
    assert "Create deal" in side and deal.title in side


def test_pipeline_settings(company, owner, features):
    client = logged_in(owner)
    assert client.get(reverse("app:settings_pipelines")).status_code == 200
    client.post(reverse("app:settings_pipeline_create"), {"name": "Wholesale"})
    pipeline = Pipeline.objects.get(company=company, name="Wholesale")
    assert pipeline.stages.count() == 6
    client.post(
        reverse("app:settings_stage_add", args=[pipeline.public_id]),
        {"name": "Sample sent", "probability": "40"},
    )
    stage = pipeline.stages.get(name="Sample sent")
    assert stage.kind == "open" and stage.sort_order < pipeline.stages.get(kind="won").sort_order
    # a stage that has deals cannot be deleted
    services.create_deal(company, data={"title": "X", "pipeline": pipeline, "stage": stage}, by=owner)
    client.post(reverse("app:settings_stage_delete", args=[stage.public_id]))
    assert Stage.objects.filter(pk=stage.pk).exists()
    # won and lost always stay
    client.post(reverse("app:settings_stage_delete", args=[pipeline.stages.get(kind="won").public_id]))
    assert pipeline.stages.filter(kind="won").exists()
    assert client.get(reverse("app:settings_pipeline", args=[pipeline.public_id])).status_code == 200
    assert client.get(reverse("app:settings_products")).status_code == 200


def test_deal_list_table_and_menu(company, owner, features):
    services.create_deal(company, data={"title": "Big order", "value": 9}, by=owner)
    client = logged_in(owner)
    rows = client.get(reverse("app:deal_list"), {"draw": 1, "start": 0, "length": 10}, headers=XHR).json()
    assert rows["recordsTotal"] == 1 and "Big order" in rows["data"][0]["0"]
    home = client.get(reverse("app:dashboard")).content.decode()
    assert reverse("app:deals") in home


def test_without_sales_in_the_plan_deals_are_closed(company, owner, plan):
    assert logged_in(owner).get(reverse("app:deals")).status_code == 403
    assert reverse("app:deals") not in logged_in(owner).get(reverse("app:dashboard")).content.decode()
