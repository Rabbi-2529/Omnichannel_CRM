"""/app/deals/ (board, list, deal page) and Settings -> Pipelines / Products."""

import uuid
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, ProtectedError, Q, RestrictedError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.models import User
from apps.company_admin.views import render_settings
from apps.core import audit
from apps.core.access import company_required, feature_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.realtime import push_to_company
from apps.core.shortcuts import get_for_company_or_404
from apps.crm import services as crm_services
from apps.crm.forms import ActivityForm
from apps.crm.models import Activity, Contact
from apps.rbac.decorators import require_perm

from . import services
from .forms import DealForm, DealItemForm, LostForm, PipelineForm, ProductForm, StageForm
from .models import Deal, DealItem, Pipeline, Product, Stage

SEE = "deals.view_own"


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _deal(request, deal_id) -> Deal:
    visible = services.visible_deals(request.user, request.company).select_related(
        "pipeline", "stage", "contact", "account", "owner", "conversation"
    )
    return get_for_company_or_404(visible, request.company, public_id=deal_id)


def _wants_json(request) -> bool:
    return request.headers.get(
        "X-Requested-With"
    ) == "XMLHttpRequest" or "application/json" in request.headers.get("Accept", "")


def _pick_pipeline(request, items: list[Pipeline]) -> Pipeline:
    wanted = request.GET.get("pipeline") or request.session.get("deals_pipeline")
    chosen = next((p for p in items if str(p.public_id) == str(wanted)), None)
    chosen = chosen or next((p for p in items if p.is_default), items[0])
    request.session["deals_pipeline"] = str(chosen.public_id)
    return chosen


def _filter_deals(queryset, params, user):
    owner = params.get("owner") or ""
    if owner == "me":
        queryset = queryset.filter(owner=user)
    elif owner == "none":
        queryset = queryset.filter(owner__isnull=True)
    elif _is_uuid(owner):
        queryset = queryset.filter(owner__public_id=owner)
    term = (params.get("q") or "").strip()
    if term:
        queryset = queryset.filter(
            Q(title__icontains=term)
            | Q(contact__full_name__icontains=term)
            | Q(account__name__icontains=term)
        )
    status = params.get("status") or ""
    if status in Deal.Status.values:
        queryset = queryset.filter(status=status)
    pipeline = params.get("pipeline") or ""
    if _is_uuid(pipeline):
        queryset = queryset.filter(pipeline__public_id=pipeline)
    stage = params.get("stage") or ""
    if _is_uuid(stage):
        queryset = queryset.filter(stage__public_id=stage)
    return queryset


def _people(request):
    if not request.user.can("deals.view_all"):
        return []
    return User.objects.filter(company=request.company, status=User.Status.ACTIVE).order_by("full_name")


def _board_context(request, pipeline: Pipeline) -> dict:
    deals = _filter_deals(services.visible_deals(request.user, request.company), request.GET, request.user)
    return {
        "pipeline": pipeline,
        "columns": services.board(pipeline, deals),
        "totals": services.pipeline_totals(pipeline, deals),
        "lost_reasons": services.lost_reasons(request.company),
    }


@company_required
@feature_required("sales")
@require_perm(SEE)
def deal_board(request):
    items = services.pipelines(request.company)
    pipeline = _pick_pipeline(request, items)
    context = {
        "pipelines": items,
        "filters": {k: request.GET.get(k, "") for k in ("owner", "q")},
        "people": _people(request),
        **_board_context(request, pipeline),
    }
    return render(request, "sales/board.html", context)


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_GET
def deal_board_part(request):
    items = services.pipelines(request.company)
    pipeline = _pick_pipeline(request, items)
    return render(request, "sales/_board.html", _board_context(request, pipeline))


DEAL_COLUMNS = [
    "title",
    "contact__full_name",
    "stage__sort_order",
    "value",
    "expected_close",
    "owner__full_name",
    None,
]


@company_required
@feature_required("sales")
@require_perm(SEE)
def deal_list(request):
    visible = services.visible_deals(request.user, request.company)
    if is_datatable_request(request):
        return datatable_response(
            request,
            visible.select_related("contact", "account", "stage", "pipeline", "owner"),
            columns=DEAL_COLUMNS,
            search=lambda qs, term: qs.filter(
                Q(title__icontains=term)
                | Q(contact__full_name__icontains=term)
                | Q(account__name__icontains=term)
            ),
            filters=lambda qs, params: _filter_deals(qs, params, request.user),
            row_template="sales/_row.html",
            default_order=["-created_at"],
        )
    items = services.pipelines(request.company)
    return render(
        request,
        "sales/list.html",
        {
            "pipelines": items,
            "filters": {k: request.GET.get(k, "") for k in ("owner", "status", "pipeline", "q")},
            "people": _people(request),
            "statuses": Deal.Status.choices,
        },
    )


@company_required
@feature_required("sales")
@require_perm(SEE)
def deal_create(request):
    items = services.pipelines(request.company)
    pipeline = _pick_pipeline(request, items)
    initial = {"owner": request.user, "stage": services.first_open_stage(pipeline)}
    contact_id = request.GET.get("contact", "")
    if _is_uuid(contact_id):
        contact = Contact.objects.for_company(request.company).alive().filter(public_id=contact_id).first()
        if contact:
            initial.update(contact=contact, title=_("Deal with %(name)s") % {"name": contact.full_name})
            if contact.account_id:
                initial["account"] = contact.account
    stage_id = request.GET.get("stage", "")
    if _is_uuid(stage_id):
        stage = Stage.objects.for_company(request.company).filter(public_id=stage_id).first()
        if stage:
            initial["stage"] = stage
    form = DealForm(
        request.POST or None, company=request.company, user=request.user, pipelines=items, initial=initial
    )
    if request.method == "POST" and form.is_valid():
        deal = services.create_deal(request.company, data=form.deal_data(), by=request.user)
        messages.success(request, _("The deal is saved."))
        return redirect("app:deal_detail", deal_id=deal.public_id)
    return render(request, "sales/form.html", {"form": form, "title": _("New deal")})


@company_required
@feature_required("sales")
@require_perm(SEE)
def deal_detail(request, deal_id):
    deal = _deal(request, deal_id)
    activities = (
        Activity.objects.for_company(request.company)
        .filter(deal=deal)
        .select_related("user", "task", "contact")[:100]
    )
    return render(
        request,
        "sales/detail.html",
        {
            "deal": deal,
            "activities": activities,
            "activity_form": ActivityForm(),
            "items": deal.items.select_related("product"),
            "item_form": DealItemForm(company=request.company),
            "stages": deal.pipeline.stages.order_by("sort_order", "id"),
            "lost_reasons": services.lost_reasons(request.company),
            "can_delete": request.user.can("deals.view_all") or deal.owner_id == request.user.pk,
            "has_products": Product.objects.for_company(request.company).filter(is_active=True).exists(),
        },
    )


@company_required
@feature_required("sales")
@require_perm(SEE)
def deal_edit(request, deal_id):
    deal = _deal(request, deal_id)
    items = services.pipelines(request.company)
    form = DealForm(
        request.POST or None,
        company=request.company,
        user=request.user,
        pipelines=items,
        instance=deal,
        initial={"stage": deal.stage},
    )
    if request.method == "POST" and form.is_valid():
        data = form.deal_data()
        deal.refresh_from_db()
        pipeline = data.pop("pipeline")
        if pipeline.pk != deal.pipeline_id:
            services.change_pipeline(deal, pipeline, by=request.user)
            deal.refresh_from_db()
        if form.fields["value"].disabled:
            data.pop("value", None)
        services.update_deal(deal, data=data, by=request.user)
        messages.success(request, _("The deal is saved."))
        return redirect("app:deal_detail", deal_id=deal.public_id)
    return render(request, "sales/form.html", {"form": form, "title": deal.title, "deal": deal})


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_POST
def deal_move(request, deal_id):
    """Drag and drop on the board (or the stage bar of the deal page)."""
    deal = _deal(request, deal_id)
    stage_id = request.POST.get("stage", "")
    stage = deal.pipeline.stages.filter(public_id=stage_id).first() if _is_uuid(stage_id) else None
    if stage is None:
        if _wants_json(request):
            return JsonResponse({"ok": False, "error": _("That stage is not in this pipeline.")}, status=400)
        messages.error(request, _("That stage is not in this pipeline."))
        return redirect("app:deal_detail", deal_id=deal.public_id)
    form = LostForm(request.POST)
    reason = form.cleaned_data["lost_reason"] if form.is_valid() else ""
    services.move_deal(deal, stage, by=request.user, lost_reason=reason)
    if _wants_json(request):
        return JsonResponse({"ok": True, "stage": str(stage.public_id)})
    back = request.POST.get("next", "")
    return redirect(back if back.startswith("/app/") else reverse("app:deal_detail", args=[deal.public_id]))


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_POST
def deal_close(request, deal_id):
    deal = _deal(request, deal_id)
    action = request.POST.get("action")
    form = LostForm(request.POST)
    reason = form.cleaned_data["lost_reason"] if form.is_valid() else ""
    try:
        if action == "won":
            services.close_deal(deal, "won", by=request.user)
            messages.success(request, _("Well done! The deal is won."))
        elif action == "lost":
            services.close_deal(deal, "lost", by=request.user, lost_reason=reason)
            messages.success(request, _("The deal is marked as lost."))
        elif action == "reopen":
            services.reopen_deal(deal, by=request.user)
            messages.success(request, _("The deal is open again."))
    except ValueError:
        messages.error(request, _("This pipeline has no stage for that. Check Settings -> Pipelines."))
    return redirect("app:deal_detail", deal_id=deal.public_id)


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_POST
def deal_delete(request, deal_id):
    deal = _deal(request, deal_id)
    if not (request.user.can("deals.view_all") or deal.owner_id == request.user.pk):
        raise PermissionDenied
    services.delete_deal(deal, by=request.user, request=request)
    messages.success(request, _("The deal is deleted."))
    return redirect("app:deals")


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_POST
def deal_activity_add(request, deal_id):
    deal = _deal(request, deal_id)
    form = ActivityForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        extra = {}
        if data["kind"] == Activity.Kind.CALL:
            extra = {"direction": data.get("direction") or "out", "minutes": data.get("minutes")}
        elif data["kind"] == Activity.Kind.MEETING and data.get("minutes"):
            extra = {"minutes": data["minutes"]}
        crm_services.add_activity(
            request.company,
            kind=data["kind"],
            body=data["body"],
            contact=deal.contact,
            deal=deal,
            user=request.user,
            data=extra,
            happened_at=data["happened_at"],
        )
        if request.headers.get("HX-Request"):
            return HttpResponse(status=204)
        messages.success(request, _("Added to the timeline."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:deal_detail", deal_id=deal.public_id)


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_POST
def deal_item_add(request, deal_id):
    deal = _deal(request, deal_id)
    form = DealItemForm(request.POST, company=request.company)
    if form.is_valid():
        data = form.cleaned_data
        services.add_item(
            deal,
            product=data.get("product"),
            name=(data.get("name") or "").strip(),
            quantity=data.get("quantity") or Decimal("1"),
            unit_price=data.get("unit_price"),
        )
        messages.success(request, _("The product is added."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:deal_detail", deal_id=deal.public_id)


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_POST
def deal_item_delete(request, item_id):
    item = get_for_company_or_404(DealItem.objects.select_related("deal"), request.company, public_id=item_id)
    if not services.can_see(request.user, item.deal):
        raise PermissionDenied
    deal = item.deal
    services.remove_item(item)
    messages.success(request, _("Removed."))
    return redirect("app:deal_detail", deal_id=deal.public_id)


@company_required
@feature_required("sales")
@require_perm(SEE)
@require_POST
def deal_from_conversation(request, conversation_id):
    from apps.inbox.services import get_visible_or_404

    conversation = get_visible_or_404(request.user, request.company, conversation_id)
    deal = services.deal_from_conversation(conversation, by=request.user)
    url = reverse("app:deal_detail", args=[deal.public_id])
    if _wants_json(request):
        return JsonResponse({"ok": True, "url": url, "title": deal.title})
    messages.success(request, _("The deal is created."))
    return redirect(url)


# --- Settings: pipelines and stages ---------------------------------------------------------------
def _pipelines_changed(request) -> None:
    push_to_company(request.company.pk, "sales.settings", {})


@company_required
@feature_required("sales")
@require_perm("settings.sales")
def pipeline_list(request):
    items = services.pipelines(request.company)
    counts = dict(
        Deal.objects.for_company(request.company).values_list("pipeline").annotate(n=Count("id")).order_by()
    )
    for pipeline in items:
        pipeline.deal_count = counts.get(pipeline.pk, 0)
        pipeline.stage_list = list(pipeline.stages.order_by("sort_order", "id"))
    return render_settings(request, "sales/settings/pipelines.html", {"pipelines": items})


@company_required
@feature_required("sales")
@require_perm("settings.sales")
def pipeline_create(request):
    form = PipelineForm(request.POST or None, company=request.company)
    if request.method == "POST" and form.is_valid():
        pipeline = services.create_pipeline(request.company, form.cleaned_data["name"])
        if form.cleaned_data["is_default"]:
            services.set_default_pipeline(pipeline)
        audit.log("pipeline.created", request=request, obj=pipeline, changes={"name": pipeline.name})
        _pipelines_changed(request)
        messages.success(request, _("The pipeline is added with the usual stages. Rename them as you like."))
        return redirect("app:settings_pipeline", pipeline_id=pipeline.public_id)
    return render_settings(
        request, "sales/settings/pipeline_form.html", {"form": form, "title": _("New pipeline")}
    )


def _pipeline(request, pipeline_id) -> Pipeline:
    return get_for_company_or_404(Pipeline, request.company, public_id=pipeline_id)


@company_required
@feature_required("sales")
@require_perm("settings.sales")
def pipeline_edit(request, pipeline_id):
    pipeline = _pipeline(request, pipeline_id)
    form = PipelineForm(request.POST or None, company=request.company, instance=pipeline)
    if request.method == "POST" and form.is_valid():
        form.save()
        if form.cleaned_data["is_default"]:
            services.set_default_pipeline(pipeline)
        elif not Pipeline.objects.for_company(request.company).filter(is_default=True).exists():
            services.set_default_pipeline(pipeline)  # there is always one default
        audit.log("pipeline.updated", request=request, obj=pipeline, changes={"name": pipeline.name})
        _pipelines_changed(request)
        messages.success(request, _("The pipeline is saved."))
        return redirect("app:settings_pipeline", pipeline_id=pipeline.public_id)
    stages = list(pipeline.stages.annotate(deal_count=Count("deals")).order_by("sort_order", "id"))
    return render_settings(
        request,
        "sales/settings/pipeline_form.html",
        {
            "form": form,
            "title": pipeline.name,
            "pipeline": pipeline,
            "stages": stages,
            "stage_form": StageForm(company=request.company),
            "can_delete": Pipeline.objects.for_company(request.company).count() > 1,
        },
    )


@company_required
@feature_required("sales")
@require_perm("settings.sales")
@require_POST
def pipeline_delete(request, pipeline_id):
    pipeline = _pipeline(request, pipeline_id)
    if Pipeline.objects.for_company(request.company).count() < 2:
        messages.error(request, _("Keep at least one pipeline."))
        return redirect("app:settings_pipeline", pipeline_id=pipeline.public_id)
    if pipeline.deals.exists():
        messages.error(request, _("This pipeline still has deals. Move or delete them first."))
        return redirect("app:settings_pipeline", pipeline_id=pipeline.public_id)
    audit.log("pipeline.deleted", request=request, obj=pipeline, changes={"name": pipeline.name})
    was_default = pipeline.is_default
    pipeline.delete()
    if was_default:
        services.set_default_pipeline(Pipeline.objects.for_company(request.company).first())
    _pipelines_changed(request)
    messages.success(request, _("The pipeline is deleted."))
    return redirect("app:settings_pipelines")


@company_required
@feature_required("sales")
@require_perm("settings.sales")
@require_POST
def stage_add(request, pipeline_id):
    pipeline = _pipeline(request, pipeline_id)
    form = StageForm(request.POST, company=request.company)
    if form.is_valid():
        stage = form.save(commit=False)
        stage.pipeline = pipeline
        stage.kind = Stage.Kind.OPEN
        # new open stages go before Won / Lost
        closed = pipeline.stages.exclude(kind=Stage.Kind.OPEN).order_by("sort_order")
        last_open = pipeline.open_stages().order_by("-sort_order").first()
        stage.sort_order = (last_open.sort_order + 1) if last_open else 0
        for index, other in enumerate(closed, start=stage.sort_order + 1):
            Stage.objects.filter(pk=other.pk).update(sort_order=index)
        stage.save()
        _pipelines_changed(request)
        messages.success(request, _("The stage is added."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:settings_pipeline", pipeline_id=pipeline.public_id)


def _stage(request, stage_id) -> Stage:
    return get_for_company_or_404(
        Stage.objects.select_related("pipeline"), request.company, public_id=stage_id
    )


@company_required
@feature_required("sales")
@require_perm("settings.sales")
@require_POST
def stage_edit(request, stage_id):
    stage = _stage(request, stage_id)
    form = StageForm(request.POST, company=request.company, instance=stage)
    if form.is_valid():
        form.save()
        _pipelines_changed(request)
        messages.success(request, _("The stage is saved."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:settings_pipeline", pipeline_id=stage.pipeline.public_id)


@company_required
@feature_required("sales")
@require_perm("settings.sales")
@require_POST
def stage_move(request, stage_id):
    """Up / down among the open stages (Won and Lost stay last)."""
    stage = _stage(request, stage_id)
    if stage.kind == Stage.Kind.OPEN:
        stages = list(stage.pipeline.open_stages().order_by("sort_order", "id"))
        index = stages.index(stage)
        target = index - 1 if request.POST.get("direction") == "up" else index + 1
        if 0 <= target < len(stages):
            stages[index], stages[target] = stages[target], stages[index]
            for order, item in enumerate(stages):
                Stage.objects.filter(pk=item.pk).update(sort_order=order)
            closed = stage.pipeline.stages.exclude(kind=Stage.Kind.OPEN).order_by("sort_order", "id")
            for order, item in enumerate(closed, start=len(stages)):
                Stage.objects.filter(pk=item.pk).update(sort_order=order)
            _pipelines_changed(request)
    return redirect("app:settings_pipeline", pipeline_id=stage.pipeline.public_id)


@company_required
@feature_required("sales")
@require_perm("settings.sales")
@require_POST
def stage_delete(request, stage_id):
    stage = _stage(request, stage_id)
    pipeline = stage.pipeline
    if stage.kind != Stage.Kind.OPEN:
        messages.error(request, _("Every pipeline keeps its Won and Lost stages. You can rename them."))
    elif pipeline.open_stages().count() < 2:
        messages.error(request, _("Keep at least one open stage."))
    else:
        try:
            stage.delete()
        except (ProtectedError, RestrictedError):
            messages.error(request, _("This stage still has deals. Move them to another stage first."))
        else:
            _pipelines_changed(request)
            messages.success(request, _("The stage is deleted."))
    return redirect("app:settings_pipeline", pipeline_id=pipeline.public_id)


# --- Settings: products ---------------------------------------------------------------------------
@company_required
@feature_required("sales")
@require_perm("settings.sales")
def product_list(request):
    products = Product.objects.for_company(request.company)
    return render_settings(request, "sales/settings/products.html", {"products": products})


@company_required
@feature_required("sales")
@require_perm("settings.sales")
def product_create(request):
    return _product_form(request, None)


@company_required
@feature_required("sales")
@require_perm("settings.sales")
def product_edit(request, product_id):
    return _product_form(request, get_for_company_or_404(Product, request.company, public_id=product_id))


def _product_form(request, product):
    form = ProductForm(request.POST or None, company=request.company, instance=product)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        audit.log(
            "product.updated" if product else "product.created",
            request=request,
            obj=saved,
            changes={"name": saved.name, "price": str(saved.price)},
        )
        messages.success(request, _("The product is saved."))
        return redirect("app:settings_products")
    return render_settings(
        request,
        "sales/settings/product_form.html",
        {"form": form, "product": product, "title": product.name if product else _("New product")},
    )


@company_required
@feature_required("sales")
@require_perm("settings.sales")
@require_POST
def product_delete(request, product_id):
    product = get_for_company_or_404(Product, request.company, public_id=product_id)
    audit.log("product.deleted", request=request, obj=product, changes={"name": product.name})
    product.delete()  # deal lines keep their own name and price
    messages.success(request, _("The product is deleted."))
    return redirect("app:settings_products")
