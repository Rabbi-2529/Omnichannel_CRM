"""Contacts: list (DataTables), page with timeline, form, bulk actions, export, duplicates and
merge, identities, saved views."""

import datetime as dt
import uuid

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import JsonResponse, QueryDict
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.core import audit
from apps.core.access import company_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm

from . import exports, services
from .forms import ActivityForm, ContactForm, IdentityForm, SegmentForm, TaskForm, clean_segment_filters
from .models import Account, Activity, Contact, ContactIdentity, CustomField, Segment, Tag, Task

CONTACT_COLUMNS = [
    None,
    "full_name",
    "mobile",
    "account__name",
    "owner__full_name",
    "lifecycle_stage",
    "created_at",
]


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _date(value):
    try:
        return dt.date.fromisoformat(str(value))
    except ValueError:
        return None


def contact_queryset(request):
    return Contact.objects.for_company(request.company).alive()


def filter_contacts(queryset, params, user, company):
    """The contact list filters (also used by bulk actions, export and saved views)."""
    segment_id = params.get("segment")
    if segment_id and _is_uuid(segment_id):
        segment = Segment.objects.for_company(company).filter(public_id=segment_id).first()
        if segment is not None:
            merged = QueryDict(mutable=True)
            merged.update(segment.filters)
            for key, value in params.items():
                if value and key != "segment":
                    merged[key] = value
            params = merged
    term = (params.get("q") or params.get("search[value]") or "").strip()
    if term:
        query = Q(full_name__icontains=term) | Q(email__icontains=term)
        digits = services.phone_search_digits(term)
        if len(digits) >= 3:
            query |= Q(mobile__contains=digits)
        queryset = queryset.filter(query)
    stage = params.get("stage")
    if stage in Contact.Stage.values:
        queryset = queryset.filter(lifecycle_stage=stage)
    owner = params.get("owner")
    if owner == "me":
        queryset = queryset.filter(owner=user)
    elif owner == "none":
        queryset = queryset.filter(owner__isnull=True)
    elif owner and _is_uuid(owner):
        queryset = queryset.filter(owner__public_id=owner)
    tag = params.get("tag")
    if tag and _is_uuid(tag):
        queryset = queryset.filter(tags__public_id=tag)
    account = params.get("account")
    if account and _is_uuid(account):
        queryset = queryset.filter(account__public_id=account)
    source = params.get("source")
    if source in Contact.Source.values:
        queryset = queryset.filter(source=source)
    created_from, created_to = _date(params.get("created_from")), _date(params.get("created_to"))
    if created_from:
        queryset = queryset.filter(created_at__date__gte=created_from)
    if created_to:
        queryset = queryset.filter(created_at__date__lte=created_to)
    return queryset


def _contact(request, contact_id) -> Contact:
    return get_for_company_or_404(
        contact_queryset(request).select_related("account", "owner"), request.company, public_id=contact_id
    )


# --- List -----------------------------------------------------------------------------------------
@company_required
@require_perm("contacts.view")
def contact_list(request):
    company = request.company
    if is_datatable_request(request):
        return datatable_response(
            request,
            contact_queryset(request).select_related("account", "owner").prefetch_related("tags"),
            columns=CONTACT_COLUMNS,
            filters=lambda qs, params: filter_contacts(qs, params, request.user, company),
            row_template="crm/contacts/_row.html",
            default_order=["-created_at"],
            row_attrs=lambda c: {"data-href": f"/app/contacts/{c.public_id}/"},
        )
    segments = Segment.objects.for_company(company).filter(Q(is_shared=True) | Q(created_by=request.user))
    stage_counts = dict(
        contact_queryset(request)
        .values_list("lifecycle_stage")
        .annotate(n=Count("id"))
        .values_list("lifecycle_stage", "n")
    )
    active_segment = None
    if _is_uuid(request.GET.get("segment", "")):
        active_segment = segments.filter(public_id=request.GET["segment"]).first()
    filters = {
        k: request.GET.get(k, "")
        for k in ("q", "stage", "owner", "tag", "account", "source", "created_from", "created_to")
    }
    if active_segment is not None:
        filters = {**filters, **{k: v for k, v in active_segment.filters.items() if not filters.get(k)}}
    return render(
        request,
        "crm/contacts/list.html",
        {
            "filters": filters,
            "segments": segments,
            "active_segment": active_segment,
            "stages": Contact.Stage.choices,
            "sources": Contact.Source.choices,
            "stage_counts": stage_counts,
            "total": sum(stage_counts.values()),
            "tags": Tag.objects.for_company(company),
            "people": User.objects.filter(company=company)
            .exclude(status=User.Status.INACTIVE)
            .order_by("full_name"),
            "filter_account": Account.objects.for_company(company)
            .filter(public_id=filters["account"])
            .first()
            if _is_uuid(filters["account"])
            else None,
            "limit": company.limit("max_contacts"),
            "duplicates": services.duplicates_count(company) if request.user.can("contacts.merge") else 0,
        },
    )


@company_required
@require_perm("contacts.view")
def contact_lookup(request):
    """Select2 search: {results: [{id, text}], pagination: {more}}."""
    term = (request.GET.get("q") or "").strip()
    page = max(1, int(request.GET.get("page") or 1)) if str(request.GET.get("page") or "1").isdigit() else 1
    queryset = filter_contacts(
        contact_queryset(request), {"q": term}, request.user, request.company
    ).order_by("full_name", "pk")
    rows = list(queryset[(page - 1) * 20 : page * 20 + 1])
    return JsonResponse(
        {
            "results": [
                {"id": str(c.public_id), "text": f"{c.full_name} · {c.mobile or c.email}".rstrip(" ·")}
                for c in rows[:20]
            ],
            "pagination": {"more": len(rows) > 20},
        }
    )


# --- One contact ----------------------------------------------------------------------------------
@company_required
@require_perm("contacts.create")
def contact_create(request):
    initial = {}
    if _is_uuid(request.GET.get("account", "")):
        account = (
            Account.objects.for_company(request.company).filter(public_id=request.GET["account"]).first()
        )
        if account:
            initial["account"] = account
    form = ContactForm(request.POST or None, company=request.company, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            contact = services.create_contact(
                request.company, data=form.contact_data(), tags=form.cleaned_data["tags"], by=request.user
            )
        except ValidationError as error:
            for text in error.messages:
                form.add_error(None, text)
        else:
            twins = form.possible_duplicates(exclude=contact)
            if twins:
                messages.warning(
                    request,
                    _(
                        "Saved. %(n)s other contacts have the same mobile number or email; "
                        "see Duplicates to merge them."
                    )
                    % {"n": len(twins)},
                )
            else:
                messages.success(request, _("The contact is saved."))
            return redirect("app:contact_detail", contact_id=contact.public_id)
    return render(request, "crm/contacts/form.html", {"form": form, "title": _("New contact")})


@company_required
@require_perm("contacts.view")
def contact_detail(request, contact_id):
    contact = _contact(request, contact_id)
    company = request.company
    activities = (
        Activity.objects.for_company(company).filter(contact=contact).select_related("user", "task")[:100]
    )
    tasks = (
        Task.objects.for_company(company)
        .filter(contact=contact)
        .select_related("assigned_to")
        .order_by("status", "due_at")
    )
    custom = []
    for field in CustomField.objects.for_company(company).filter(entity=CustomField.Entity.CONTACT):
        custom.append({"field": field, "value": (contact.custom_fields or {}).get(field.key)})
    conversations, start_channels = [], []
    if request.user.can("inbox.view_assigned"):
        from apps.channels.adapters import get_adapter
        from apps.channels.models import ChannelAccount
        from apps.inbox.services import visible_conversations

        conversations = list(
            visible_conversations(request.user, company)
            .filter(contact=contact)
            .select_related("channel_account", "assigned_to")
            .order_by("-last_message_at")[:10]
        )
        if request.user.can("inbox.reply"):
            start_channels = [
                c
                for c in ChannelAccount.objects.for_company(company).exclude(
                    status=ChannelAccount.Status.DISABLED
                )
                if get_adapter(c).can_start
            ]
    return render(
        request,
        "crm/contacts/detail.html",
        {
            "contact": contact,
            "activities": activities,
            "tasks": tasks,
            "open_tasks": [t for t in tasks if t.status == Task.Status.OPEN],
            "custom": custom,
            "identities": contact.identities.all(),
            "activity_form": ActivityForm(),
            "task_form": TaskForm(company=company, initial={"contact": contact, "assigned_to": request.user}),
            "identity_form": IdentityForm(company=company),
            "tags": contact.tags.all(),
            "perms_delete": request.user.can("contacts.delete"),
            "conversations": conversations,
            "start_channels": start_channels,
            **_contact_work(request, contact),
        },
    )


def _contact_work(request, contact) -> dict:
    """Deals, tickets and campaign opt-outs of a contact, when the plan and the person allow them."""
    company, user = request.company, request.user
    context = {"deals": None, "tickets": None, "optouts": None}
    if company.has_feature("sales") and user.can("deals.view_own"):
        from apps.sales.services import visible_deals

        context["deals"] = list(
            visible_deals(user, company)
            .filter(contact=contact)
            .select_related("stage")
            .order_by("status", "-updated_at")[:8]
        )
    if company.has_feature("helpdesk") and user.can("tickets.view_own"):
        from apps.tickets.services import visible_tickets

        context["tickets"] = list(
            visible_tickets(user, company).filter(contact=contact).order_by("-number")[:8]
        )
    if company.has_feature("campaigns"):
        said_no = set(contact.opted_out or [])
        context["optouts"] = [
            {"channel": value, "label": label, "out": value in said_no}
            for value, label in (("sms", "SMS"), ("whatsapp", "WhatsApp"), ("email", _("Email")))
        ]
    return context


@company_required
@require_perm("contacts.edit")
def contact_edit(request, contact_id):
    contact = _contact(request, contact_id)
    form = ContactForm(request.POST or None, company=request.company, instance=contact)
    if request.method == "POST" and form.is_valid():
        data = form.contact_data()
        contact.refresh_from_db()  # the form changed the instance in memory; the service compares
        services.update_contact(contact, data=data, tags=form.cleaned_data["tags"], by=request.user)
        messages.success(request, _("The contact is saved."))
        return redirect("app:contact_detail", contact_id=contact.public_id)
    return render(
        request, "crm/contacts/form.html", {"form": form, "title": contact.full_name, "contact": contact}
    )


@company_required
@require_perm("contacts.delete")
@require_POST
def contact_delete(request, contact_id):
    contact = _contact(request, contact_id)
    services.delete_contacts(
        request.company, Contact.objects.filter(pk=contact.pk), by=request.user, request=request
    )
    messages.success(request, _("%(name)s is deleted.") % {"name": contact.full_name})
    return redirect("app:contacts")


# --- Bulk actions ---------------------------------------------------------------------------------
BULK_PERMS = {
    "tag": "contacts.edit",
    "untag": "contacts.edit",
    "owner": "contacts.edit",
    "stage": "contacts.edit",
    "delete": "contacts.delete",
}


@company_required
@require_perm("contacts.edit", "contacts.delete", require_all=False)
@require_POST
def contact_bulk(request):
    action = request.POST.get("action", "")
    if action not in BULK_PERMS:
        messages.error(request, _("Unknown action."))
        return redirect("app:contacts")
    if not request.user.can(BULK_PERMS[action]):
        raise PermissionDenied
    company = request.company
    queryset = contact_queryset(request)
    if request.POST.get("select_all") == "1":
        params = QueryDict(request.POST.get("filters", ""))
        queryset = filter_contacts(queryset, params, request.user, company)
    else:
        ids = [i for i in request.POST.get("ids", "").split(",") if _is_uuid(i)][:5000]
        queryset = queryset.filter(public_id__in=ids)
    back = request.POST.get("next") or ""
    target = back if back.startswith("/app/contacts/") else "/app/contacts/"

    if action == "delete":
        count = services.delete_contacts(company, queryset, by=request.user, request=request)
        messages.success(request, _("%(n)s contacts deleted.") % {"n": count})
    elif action in ("tag", "untag"):
        tags = list(
            Tag.objects.for_company(company).filter(
                public_id__in=[t for t in request.POST.getlist("tags") if _is_uuid(t)]
            )
        )
        if not tags:
            messages.error(request, _("Choose a tag."))
            return redirect(target)
        count = services.bulk_tag(company, queryset, tags, remove=action == "untag")
        messages.success(request, _("Tags changed on %(n)s contacts.") % {"n": count})
    elif action == "owner":
        value = request.POST.get("owner", "")
        owner = None
        if value and value != "none":
            owner = (
                User.objects.filter(company=company, public_id=value if _is_uuid(value) else None)
                .exclude(status=User.Status.INACTIVE)
                .first()
            )
            if owner is None:
                messages.error(request, _("Choose a person."))
                return redirect(target)
        count = services.bulk_update(company, queryset, owner=owner)
        messages.success(request, _("Owner changed on %(n)s contacts.") % {"n": count})
    elif action == "stage":
        stage = request.POST.get("stage", "")
        if stage not in Contact.Stage.values:
            messages.error(request, _("Choose a stage."))
            return redirect(target)
        count = services.bulk_update(company, queryset, lifecycle_stage=stage)
        messages.success(request, _("Stage changed on %(n)s contacts.") % {"n": count})
    return redirect(target)


# --- Export ---------------------------------------------------------------------------------------
@company_required
@require_perm("contacts.export")
def contact_export(request):
    queryset = filter_contacts(contact_queryset(request), request.GET, request.user, request.company)
    file_format = "xlsx" if request.GET.get("format") == "xlsx" else "csv"
    count = queryset.count()
    audit.log(
        "contacts.exported",
        request=request,
        company=request.company,
        changes={"count": count, "format": file_format, "filters": clean_segment_filters(request.GET)},
    )
    name = f"contacts-{timezone.localdate():%Y-%m-%d}"
    if file_format == "xlsx":
        return exports.xlsx_response(queryset, request.company, name)
    return exports.csv_response(queryset, request.company, name)


# --- Duplicates and merge -------------------------------------------------------------------------
@company_required
@require_perm("contacts.merge")
def contact_duplicates(request):
    return render(
        request, "crm/contacts/duplicates.html", {"groups": services.duplicate_groups(request.company)}
    )


@company_required
@require_perm("contacts.merge")
def contact_merge(request):
    ids = [i for i in (request.POST.getlist("ids") or request.GET.get("ids", "").split(",")) if _is_uuid(i)][
        :20
    ]
    contacts = list(
        contact_queryset(request)
        .filter(public_id__in=ids)
        .select_related("account", "owner")
        .prefetch_related("tags")
        .order_by("created_at")
    )
    if len(contacts) < 2:
        messages.error(request, _("Choose at least two contacts to merge."))
        return redirect("app:contacts_duplicates")
    if request.method == "POST":
        primary_id = request.POST.get("primary", "")
        primary = next((c for c in contacts if str(c.public_id) == primary_id), None)
        if primary is None:
            messages.error(request, _("Choose the contact to keep."))
        else:
            try:
                services.merge_contacts(
                    primary, [c for c in contacts if c.pk != primary.pk], by=request.user, request=request
                )
            except ValidationError as error:
                for text in error.messages:
                    messages.error(request, text)
            else:
                messages.success(
                    request,
                    _("%(n)s contacts were merged into %(name)s.")
                    % {"n": len(contacts) - 1, "name": primary.full_name},
                )
                return redirect("app:contact_detail", contact_id=primary.public_id)
    counts = dict(
        Activity.objects.filter(contact__in=contacts)
        .values_list("contact_id")
        .annotate(n=Count("id"))
        .values_list("contact_id", "n")
    )
    for contact in contacts:
        contact.activity_count = counts.get(contact.pk, 0)
    return render(request, "crm/contacts/merge.html", {"contacts": contacts})


# --- Identities -----------------------------------------------------------------------------------
@company_required
@require_perm("contacts.edit")
@require_POST
def identity_add(request, contact_id):
    contact = _contact(request, contact_id)
    form = IdentityForm(request.POST, company=request.company)
    if form.is_valid():
        identity = form.save(commit=False)
        identity.contact = contact
        identity.save()
        services.contacts_changed(request.company.pk, [contact], what="identity")
        messages.success(request, _("Saved."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:contact_detail", contact_id=contact.public_id)


@company_required
@require_perm("contacts.edit")
@require_POST
def identity_delete(request, identity_id):
    identity = get_for_company_or_404(
        ContactIdentity.objects.select_related("contact"), request.company, public_id=identity_id
    )
    contact = identity.contact
    identity.delete()
    services.contacts_changed(request.company.pk, [contact], what="identity")
    messages.success(request, _("Removed."))
    return redirect("app:contact_detail", contact_id=contact.public_id)


# --- Timeline -------------------------------------------------------------------------------------
@company_required
@require_perm("contacts.edit")
@require_POST
def activity_add(request, contact_id):
    contact = _contact(request, contact_id)
    form = ActivityForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        extra = {}
        if data["kind"] == Activity.Kind.CALL:
            extra = {"direction": data.get("direction") or "out", "minutes": data.get("minutes")}
        elif data["kind"] == Activity.Kind.MEETING and data.get("minutes"):
            extra = {"minutes": data["minutes"]}
        services.add_activity(
            request.company,
            kind=data["kind"],
            body=data["body"],
            contact=contact,
            user=request.user,
            data=extra,
            happened_at=data["happened_at"],
        )
        if request.headers.get("HX-Request"):
            from django.http import HttpResponse

            return HttpResponse(status=204)
        messages.success(request, _("Added to the timeline."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:contact_detail", contact_id=contact.public_id)


@company_required
@require_perm("contacts.view")
@require_POST
def activity_delete(request, activity_id):
    activity = get_for_company_or_404(
        Activity.objects.select_related("contact", "account"), request.company, public_id=activity_id
    )
    if activity.kind in (Activity.Kind.SYSTEM, Activity.Kind.TASK):
        messages.error(request, _("Updates made by the system cannot be removed."))
    elif activity.user_id != request.user.pk and not request.user.can("contacts.delete"):
        raise PermissionDenied
    else:
        activity.delete()
        services.timeline_changed(activity)
        messages.success(request, _("Removed."))
    if activity.contact_id:
        return redirect("app:contact_detail", contact_id=activity.contact.public_id)
    if activity.account_id:
        return redirect("app:account_detail", account_id=activity.account.public_id)
    return redirect("app:contacts")


# --- Saved views (segments) -----------------------------------------------------------------------
@company_required
@require_perm("contacts.view")
@require_POST
def segment_save(request):
    form = SegmentForm(request.POST)
    filters = clean_segment_filters(request.POST)
    if form.is_valid():
        segment = Segment.objects.create(
            company=request.company,
            name=form.cleaned_data["name"],
            is_shared=form.cleaned_data["is_shared"],
            filters=filters,
            created_by=request.user,
        )
        messages.success(request, _("The view “%(name)s” is saved.") % {"name": segment.name})
        return redirect(f"/app/contacts/?segment={segment.public_id}")
    messages.error(request, _("Give the view a name."))
    return redirect("app:contacts")


@company_required
@require_perm("contacts.view")
@require_POST
def segment_delete(request, segment_id):
    segment = get_for_company_or_404(Segment, request.company, public_id=segment_id)
    if segment.created_by_id != request.user.pk and not request.user.can("contacts.delete"):
        raise PermissionDenied
    segment.delete()
    messages.success(request, _("The view is deleted."))
    return redirect("app:contacts")
