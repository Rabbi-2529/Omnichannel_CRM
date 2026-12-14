"""Sales pipeline logic.

Live updates (to the company's open pages; ids only, every page fetches what its user may see):
  deals.changed {id, pipeline}   the board, deal lists, the deal page, contact pages
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, Q, QuerySet, Sum
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.companies.models import Company
from apps.core import audit
from apps.core.realtime import push_to_company
from apps.crm.services import system_event

from .models import Deal, DealItem, Pipeline, Stage

# (name, probability, kind) of a new pipeline. Names are data a company can rename.
DEFAULT_STAGES = [
    ("New", 10, Stage.Kind.OPEN),
    ("Qualified", 30, Stage.Kind.OPEN),
    ("Proposal sent", 60, Stage.Kind.OPEN),
    ("Negotiation", 80, Stage.Kind.OPEN),
    ("Won", 100, Stage.Kind.WON),
    ("Lost", 0, Stage.Kind.LOST),
]
BOARD_CARDS = 50  # cards per column; the list view shows the rest
CLOSED_ON_BOARD_DAYS = 30  # won / lost deals stay on the board this long


def deals_changed(deal: Deal) -> None:
    data = {"id": str(deal.public_id), "pipeline": str(deal.pipeline.public_id)}
    if deal.contact_id:
        data["contact"] = str(deal.contact.public_id)
    push_to_company(deal.company_id, "deals.changed", data)


# --- Pipelines ------------------------------------------------------------------------------------
def create_pipeline(company: Company, name: str, *, is_default: bool = False) -> Pipeline:
    with transaction.atomic():
        order = Pipeline.objects.for_company(company).count()
        pipeline = Pipeline.objects.create(
            company=company, name=name, is_default=is_default, sort_order=order
        )
        Stage.objects.bulk_create(
            Stage(company=company, pipeline=pipeline, name=n, probability=p, kind=k, sort_order=i)
            for i, (n, p, k) in enumerate(DEFAULT_STAGES)
        )
    return pipeline


def pipelines(company: Company) -> list[Pipeline]:
    """The company's pipelines; the first visit creates "Sales pipeline" with the usual stages."""
    found = list(Pipeline.objects.for_company(company))
    if found:
        return found
    with transaction.atomic():
        Company.objects.select_for_update().filter(pk=company.pk).first()
        found = list(Pipeline.objects.for_company(company))
        if not found:
            found = [create_pipeline(company, "Sales pipeline", is_default=True)]
    return found


def default_pipeline(company: Company) -> Pipeline:
    items = pipelines(company)
    return next((p for p in items if p.is_default), items[0])


def set_default_pipeline(pipeline: Pipeline) -> None:
    with transaction.atomic():
        Pipeline.objects.for_company(pipeline.company_id).exclude(pk=pipeline.pk).update(is_default=False)
        Pipeline.objects.filter(pk=pipeline.pk).update(is_default=True)


def first_open_stage(pipeline: Pipeline) -> Stage:
    stage = pipeline.open_stages().order_by("sort_order", "id").first()
    return stage or pipeline.stages.order_by("sort_order", "id").first()


# --- Who sees what --------------------------------------------------------------------------------
def visible_deals(user, company: Company) -> QuerySet:
    queryset = Deal.objects.for_company(company)
    if user.can("deals.view_all"):
        return queryset
    return queryset.filter(owner=user)


def can_see(user, deal: Deal) -> bool:
    return user.can("deals.view_all") or deal.owner_id == user.pk


# --- Deals ----------------------------------------------------------------------------------------
DEAL_FIELDS = ("title", "contact", "account", "value", "currency", "expected_close", "owner", "description")


def _status_for(stage: Stage) -> str:
    return {Stage.Kind.WON: Deal.Status.WON, Stage.Kind.LOST: Deal.Status.LOST}.get(
        stage.kind, Deal.Status.OPEN
    )


def create_deal(company: Company, *, data: dict, by, conversation=None) -> Deal:
    pipeline = data.get("pipeline") or default_pipeline(company)
    stage = data.get("stage") or first_open_stage(pipeline)
    if stage.pipeline_id != pipeline.pk:
        raise ValueError("The stage belongs to another pipeline")
    values = {k: data[k] for k in DEAL_FIELDS if k in data and data[k] is not None}
    contact = values.get("contact")
    if contact is not None and "account" not in values and contact.account_id:
        values["account"] = contact.account
    values.setdefault("owner", by)
    now = timezone.now()
    with transaction.atomic():
        deal = Deal.objects.create(
            company=company,
            pipeline=pipeline,
            stage=stage,
            status=_status_for(stage),
            closed_at=now if stage.is_closed else None,
            conversation=conversation,
            created_by=by,
            **values,
        )
        system_event(
            company,
            contact=deal.contact,
            account=deal.account,
            deal=deal,
            user=by,
            event="deal_created",
            title=deal.title,
            stage=stage.name,
        )
    deals_changed(deal)
    from apps.api import events

    events.deal_created(deal)
    return deal


def update_deal(deal: Deal, *, data: dict, by) -> list[str]:
    """Save edited fields. A new stage goes through move_deal (timeline, won / lost)."""
    changed = []
    old_owner = deal.owner
    for field in DEAL_FIELDS:
        if field in data and getattr(deal, field) != data[field]:
            setattr(deal, field, data[field])
            changed.append(field)
    with transaction.atomic():
        if changed:
            deal.save(update_fields=[*changed, "updated_at"])
        if "owner" in changed:
            system_event(
                deal.company,
                contact=deal.contact,
                deal=deal,
                user=by,
                event="owner_changed",
                old=old_owner.full_name if old_owner else "",
                new=deal.owner.full_name if deal.owner else "",
            )
    stage = data.get("stage")
    if stage is not None and stage.pk != deal.stage_id:
        move_deal(deal, stage, by=by, lost_reason=data.get("lost_reason", ""))
        changed.append("stage")
    elif changed:
        deals_changed(deal)
    return changed


def move_deal(deal: Deal, stage: Stage, *, by, lost_reason: str = "") -> bool:
    """Move a deal to a stage of its pipeline. Won / lost stages close it; open ones reopen it.
    The move is written to the deal's (and its contact's) timeline."""
    if stage.pipeline_id != deal.pipeline_id:
        raise ValueError("The stage belongs to another pipeline")
    if stage.pk == deal.stage_id:
        return False
    with transaction.atomic():
        deal = Deal.objects.select_for_update().select_related("stage").get(pk=deal.pk)
        old = deal.stage
        if stage.pk == old.pk:
            return False
        now = timezone.now()
        old_status = deal.status
        deal.stage = stage
        deal.status = _status_for(stage)
        deal.stage_changed_at = now
        if stage.is_closed:
            deal.closed_at = deal.closed_at if old.is_closed else now
        else:
            deal.closed_at = None
        deal.lost_reason = (lost_reason or "").strip()[:255] if deal.status == Deal.Status.LOST else ""
        deal.save(
            update_fields=["stage", "status", "stage_changed_at", "closed_at", "lost_reason", "updated_at"]
        )
        if deal.status == Deal.Status.WON and old_status != Deal.Status.WON:
            event, extra = "deal_won", {}
        elif deal.status == Deal.Status.LOST and old_status != Deal.Status.LOST:
            event, extra = "deal_lost", {"reason": deal.lost_reason}
        else:
            event, extra = "deal_stage", {}
        system_event(
            deal.company,
            contact=deal.contact,
            account=deal.account,
            deal=deal,
            user=by,
            event=event,
            title=deal.title,
            old=old.name,
            new=stage.name,
            **extra,
        )
    deals_changed(deal)
    from apps.api import events

    events.deal_moved(deal, old_stage=old, won=event == "deal_won", lost=event == "deal_lost")
    _run_rules("deal_stage_changed", deal, old_stage=old)
    return True


def close_deal(deal: Deal, kind: str, *, by, lost_reason: str = "") -> bool:
    """Won / lost buttons: to the pipeline's won or lost stage."""
    stage = deal.pipeline.stage_of_kind(kind)
    if stage is None:
        raise ValueError(f"The pipeline has no {kind} stage")
    return move_deal(deal, stage, by=by, lost_reason=lost_reason)


def reopen_deal(deal: Deal, *, by) -> bool:
    return move_deal(deal, first_open_stage(deal.pipeline), by=by)


def change_pipeline(deal: Deal, pipeline: Pipeline, *, by) -> bool:
    if pipeline.pk == deal.pipeline_id:
        return False
    stage = first_open_stage(pipeline)
    old_stage = deal.stage
    with transaction.atomic():
        deal.pipeline, deal.stage = pipeline, stage
        deal.status, deal.closed_at, deal.lost_reason = Deal.Status.OPEN, None, ""
        deal.stage_changed_at = timezone.now()
        deal.save()
        system_event(
            deal.company,
            contact=deal.contact,
            deal=deal,
            user=by,
            event="deal_stage",
            title=deal.title,
            old=old_stage.name,
            new=f"{pipeline.name} · {stage.name}",
        )
    deals_changed(deal)
    return True


def delete_deal(deal: Deal, *, by, request=None) -> None:
    audit.log(
        "deal.deleted",
        request=request,
        actor=by,
        obj=deal,
        company=deal.company,
        changes={"title": deal.title},
    )
    contact = deal.contact
    deals_changed(deal)
    deal.delete()
    if contact is not None:
        push_to_company(contact.company_id, "crm.timeline.changed", {"id": str(contact.public_id)})


# --- Products on a deal ---------------------------------------------------------------------------
def recalc_value(deal: Deal) -> Decimal:
    """With product lines the deal is worth their total."""
    items = list(deal.items.all())
    if not items:
        return deal.value
    total = sum((i.total for i in items), Decimal("0")).quantize(Decimal("0.01"))
    if total != deal.value:
        Deal.objects.filter(pk=deal.pk).update(value=total, updated_at=timezone.now())
        deal.value = total
    return total


def add_item(deal: Deal, *, product=None, name: str = "", quantity=Decimal("1"), unit_price=None) -> DealItem:
    item = DealItem.objects.create(
        company=deal.company,
        deal=deal,
        product=product,
        name=(name or (product.name if product else ""))[:150],
        quantity=quantity,
        unit_price=unit_price if unit_price is not None else (product.price if product else Decimal("0")),
    )
    recalc_value(deal)
    deals_changed(deal)
    return item


def remove_item(item: DealItem) -> None:
    deal = item.deal
    item.delete()
    if not deal.items.exists():
        deals_changed(deal)
        return
    recalc_value(deal)
    deals_changed(deal)


# --- Board ----------------------------------------------------------------------------------------
def board(pipeline: Pipeline, deals: QuerySet) -> list[dict]:
    """Columns of the kanban board: every stage with its cards, count and total value.
    Won / lost columns only show deals closed in the last 30 days."""
    recent = timezone.now() - dt.timedelta(days=CLOSED_ON_BOARD_DAYS)
    deals = deals.filter(pipeline=pipeline).filter(Q(status=Deal.Status.OPEN) | Q(closed_at__gte=recent))
    stats = {
        row["stage"]: row
        for row in deals.values("stage").annotate(n=Count("id"), total=Sum("value")).order_by()
    }
    columns = []
    for stage in pipeline.stages.order_by("sort_order", "id"):
        cards = list(
            deals.filter(stage=stage)
            .select_related("contact", "owner", "account")
            .order_by("-stage_changed_at", "-id")[:BOARD_CARDS]
        )
        row = stats.get(stage.pk, {})
        columns.append(
            {
                "stage": stage,
                "deals": cards,
                "count": row.get("n", 0),
                "total": row.get("total") or Decimal("0"),
            }
        )
    return columns


def pipeline_totals(pipeline: Pipeline, deals: QuerySet) -> dict:
    open_deals = deals.filter(pipeline=pipeline, status=Deal.Status.OPEN).select_related("stage")
    total = Decimal("0")
    weighted = Decimal("0")
    count = 0
    for deal in open_deals.only("value", "stage__probability"):
        count += 1
        total += deal.value or 0
        weighted += deal.weighted_value
    month_start = timezone.localdate().replace(day=1)
    won = deals.filter(pipeline=pipeline, status=Deal.Status.WON, closed_at__date__gte=month_start).aggregate(
        n=Count("id"), total=Sum("value")
    )
    return {
        "open": count,
        "total": total,
        "weighted": weighted.quantize(Decimal("0.01")),
        "won_month": won["n"] or 0,
        "won_month_total": won["total"] or Decimal("0"),
    }


def lost_reasons(company: Company) -> list[str]:
    """Reasons typed before, most used first (offered while typing a new one)."""
    rows = (
        Deal.objects.for_company(company)
        .filter(status=Deal.Status.LOST)
        .exclude(lost_reason="")
        .values("lost_reason")
        .annotate(n=Count("id"))
        .order_by("-n")[:20]
    )
    return [r["lost_reason"] for r in rows]


def deal_from_conversation(conversation, *, by) -> Deal:
    """One click in the inbox: a deal for this customer in the default pipeline."""
    contact = conversation.contact
    deal = create_deal(
        conversation.company,
        data={
            "title": _("Deal with %(name)s") % {"name": contact.full_name},
            "contact": contact,
            "owner": by,
        },
        by=by,
        conversation=conversation,
    )
    from apps.inbox.models import ConversationEvent
    from apps.inbox.services import add_event, conversation_changed

    add_event(conversation, ConversationEvent.Kind.DEAL, user=by, deal=str(deal.public_id), title=deal.title)
    conversation_changed(conversation, "deal")
    return deal


def _run_rules(trigger: str, deal: Deal, *, old_stage) -> None:
    from apps.automation import engine

    engine.run(trigger, deal.company, deal=deal, contact=deal.contact, extra={"old_stage": old_stage})
