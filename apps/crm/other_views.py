"""Accounts, tasks, imports, and the Tags / Custom fields settings pages."""

import uuid

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.company_admin.views import render_settings
from apps.core import audit
from apps.core.access import company_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.files import private_file_response
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm

from . import imports, services
from . import tasks as crm_tasks
from .forms import (
    AccountForm,
    ActivityForm,
    CustomFieldForm,
    ImportMappingForm,
    ImportUploadForm,
    TagForm,
    TaskForm,
)
from .models import Account, Activity, Contact, ContactImport, CustomField, Tag, Task


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


# --- Accounts -------------------------------------------------------------------------------------
ACCOUNT_COLUMNS = ["name", "industry", "contact_count", "owner__full_name", "created_at"]


def _account(request, account_id) -> Account:
    return get_for_company_or_404(
        Account.objects.select_related("owner"), request.company, public_id=account_id
    )


@company_required
@require_perm("contacts.view")
def account_list(request):
    if is_datatable_request(request):
        alive = Q(contacts__deleted_at__isnull=True)
        return datatable_response(
            request,
            Account.objects.for_company(request.company)
            .select_related("owner")
            .annotate(contact_count=Count("contacts", filter=alive)),
            columns=ACCOUNT_COLUMNS,
            search=lambda qs, term: qs.filter(
                Q(name__icontains=term)
                | Q(industry__icontains=term)
                | Q(email__icontains=term)
                | Q(phone__icontains=term)
            ),
            row_template="crm/accounts/_row.html",
            default_order=["name"],
            row_attrs=lambda a: {"data-href": reverse("app:account_detail", args=[a.public_id])},
        )
    return render(request, "crm/accounts/list.html", {})


@company_required
@require_perm("contacts.view")
def account_lookup(request):
    term = (request.GET.get("q") or "").strip()
    page = int(request.GET["page"]) if str(request.GET.get("page", "")).isdigit() else 1
    queryset = Account.objects.for_company(request.company)
    if term:
        queryset = queryset.filter(name__icontains=term)
    rows = list(queryset.order_by("name", "pk")[(page - 1) * 20 : page * 20 + 1])
    return JsonResponse(
        {
            "results": [{"id": str(a.public_id), "text": a.name} for a in rows[:20]],
            "pagination": {"more": len(rows) > 20},
        }
    )


@company_required
@require_perm("contacts.create")
def account_create(request):
    form = AccountForm(request.POST or None, company=request.company)
    if request.method == "POST" and form.is_valid():
        account = form.save(commit=False)
        account.created_by = request.user
        account.save()
        services.system_event(request.company, account=account, user=request.user, event="account_created")
        services.accounts_changed(account)
        messages.success(request, _("The account is saved."))
        return redirect("app:account_detail", account_id=account.public_id)
    return render(request, "crm/accounts/form.html", {"form": form, "title": _("New account")})


@company_required
@require_perm("contacts.view")
def account_detail(request, account_id):
    account = _account(request, account_id)
    company = request.company
    contacts = account.contacts.filter(deleted_at__isnull=True).select_related("owner").order_by("full_name")
    custom = [
        {"field": f, "value": (account.custom_fields or {}).get(f.key)}
        for f in CustomField.objects.for_company(company).filter(entity=CustomField.Entity.ACCOUNT)
    ]
    return render(
        request,
        "crm/accounts/detail.html",
        {
            "account": account,
            "contacts": contacts,
            "activities": Activity.objects.for_company(company)
            .filter(Q(account=account) | Q(contact__account=account, contact__deleted_at__isnull=True))
            .select_related("user", "contact", "task")[:100],
            "tasks": Task.objects.for_company(company).filter(account=account).select_related("assigned_to"),
            "custom": custom,
            "activity_form": ActivityForm(),
            "perms_delete": request.user.can("contacts.delete"),
        },
    )


@company_required
@require_perm("contacts.edit")
def account_edit(request, account_id):
    account = _account(request, account_id)
    form = AccountForm(request.POST or None, company=request.company, instance=account)
    if request.method == "POST" and form.is_valid():
        form.save()
        services.accounts_changed(account)
        messages.success(request, _("The account is saved."))
        return redirect("app:account_detail", account_id=account.public_id)
    return render(
        request, "crm/accounts/form.html", {"form": form, "title": account.name, "account": account}
    )


@company_required
@require_perm("contacts.delete")
@require_POST
def account_delete(request, account_id):
    account = _account(request, account_id)
    services.delete_account(account, by=request.user, request=request)
    messages.success(request, _("The account is deleted. Its contacts are kept."))
    return redirect("app:accounts")


@company_required
@require_perm("contacts.edit")
@require_POST
def account_activity_add(request, account_id):
    account = _account(request, account_id)
    form = ActivityForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        services.add_activity(
            request.company,
            kind=data["kind"],
            body=data["body"],
            account=account,
            user=request.user,
            data={"minutes": data.get("minutes")} if data.get("minutes") else {},
            happened_at=data["happened_at"],
        )
        messages.success(request, _("Added to the timeline."))
    else:
        for errors in form.errors.values():
            for text in errors:
                messages.error(request, text)
    return redirect("app:account_detail", account_id=account.public_id)


# --- Tasks ----------------------------------------------------------------------------------------
TASK_COLUMNS = [None, "title", "contact__full_name", "assigned_to__full_name", "due_at", "priority", None]


def _task(request, task_id) -> Task:
    visible = services.visible_tasks(request.user, request.company).select_related(
        "contact", "assigned_to", "account"
    )
    return get_for_company_or_404(visible, request.company, public_id=task_id)


def _filter_tasks(queryset, params, user):
    view = params.get("view") or "mine"
    if view == "mine":
        queryset = queryset.filter(assigned_to=user)
    elif view == "created":
        queryset = queryset.filter(created_by=user)
    elif view == "unassigned":
        queryset = queryset.filter(assigned_to__isnull=True)
    status = params.get("status") or "open"
    now = timezone.now()
    if status == "open":
        queryset = queryset.filter(status=Task.Status.OPEN)
    elif status == "overdue":
        queryset = queryset.filter(status=Task.Status.OPEN, due_at__lt=now)
    elif status == "today":
        today = timezone.localdate()
        queryset = queryset.filter(status=Task.Status.OPEN, due_at__date__lte=today)
    elif status == "done":
        queryset = queryset.filter(status=Task.Status.DONE)
    priority = params.get("priority")
    if priority in Task.Priority.values:
        queryset = queryset.filter(priority=priority)
    person = params.get("person")
    if person and _is_uuid(person) and user.can("tasks.view_all"):
        queryset = queryset.filter(assigned_to__public_id=person)
    return queryset


@company_required
@require_perm("tasks.manage")
def task_list(request):
    visible = services.visible_tasks(request.user, request.company)
    if is_datatable_request(request):
        return datatable_response(
            request,
            visible.select_related("contact", "assigned_to", "account"),
            columns=TASK_COLUMNS,
            search=lambda qs, term: qs.filter(
                Q(title__icontains=term)
                | Q(description__icontains=term)
                | Q(contact__full_name__icontains=term)
            ),
            filters=lambda qs, params: _filter_tasks(qs, params, request.user),
            row_template="crm/tasks/_row.html",
            default_order=["due_at"],
        )
    mine = visible.filter(assigned_to=request.user, status=Task.Status.OPEN)
    now = timezone.now()
    return render(
        request,
        "crm/tasks/list.html",
        {
            "filters": {k: request.GET.get(k, "") for k in ("view", "status", "priority", "person", "q")},
            "counts": {
                "open": mine.count(),
                "overdue": mine.filter(due_at__lt=now).count(),
                "today": mine.filter(due_at__date=timezone.localdate()).count(),
            },
            "people": User.objects.filter(company=request.company, status=User.Status.ACTIVE).order_by(
                "full_name"
            )
            if request.user.can("tasks.view_all")
            else [],
            "priorities": Task.Priority.choices,
        },
    )


@company_required
@require_perm("tasks.manage")
def task_create(request):
    initial = {"assigned_to": request.user}
    if _is_uuid(request.GET.get("contact", "")):
        contact = (
            Contact.objects.for_company(request.company)
            .alive()
            .filter(public_id=request.GET["contact"])
            .first()
        )
        if contact:
            initial["contact"] = contact
    account = None
    if _is_uuid(request.GET.get("account", "")):
        account = (
            Account.objects.for_company(request.company).filter(public_id=request.GET["account"]).first()
        )
    form = TaskForm(request.POST or None, company=request.company, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.task_data()
        if account is None and _is_uuid(request.POST.get("account", "")):
            account = (
                Account.objects.for_company(request.company).filter(public_id=request.POST["account"]).first()
            )
        if account is not None:
            data["account"] = account
        task = services.create_task(request.company, data=data, by=request.user)
        messages.success(request, _("The task is saved."))
        back = request.POST.get("next", "")
        if back.startswith("/app/"):
            return redirect(back)
        return redirect("app:task_detail", task_id=task.public_id)
    return render(request, "crm/tasks/form.html", {"form": form, "title": _("New task"), "account": account})


@company_required
@require_perm("tasks.manage")
def task_detail(request, task_id):
    task = _task(request, task_id)
    form = TaskForm(request.POST or None, company=request.company, instance=task)
    if request.method == "POST" and form.is_valid():
        task.refresh_from_db()
        services.update_task(task, data=form.task_data(), by=request.user)
        messages.success(request, _("The task is saved."))
        return redirect("app:task_detail", task_id=task.public_id)
    return render(
        request,
        "crm/tasks/form.html",
        {
            "form": form,
            "title": task.title,
            "task": task,
            "history": task.activities.select_related("user").order_by("-happened_at")[:20],
        },
    )


@company_required
@require_perm("tasks.manage")
@require_POST
def task_toggle(request, task_id):
    task = _task(request, task_id)
    services.set_task_done(task, request.POST.get("done") == "1", by=request.user)
    if request.headers.get("HX-Request") or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"status": task.status})
    back = request.POST.get("next", "")
    return redirect(back if back.startswith("/app/") else reverse("app:tasks"))


@company_required
@require_perm("tasks.manage")
@require_POST
def task_delete(request, task_id):
    task = _task(request, task_id)
    if task.created_by_id != request.user.pk and not request.user.can("tasks.view_all"):
        raise PermissionDenied
    contact = task.contact
    services.delete_task(task, by=request.user)
    messages.success(request, _("The task is deleted."))
    if contact is not None:
        return redirect("app:contact_detail", contact_id=contact.public_id)
    return redirect("app:tasks")


# --- Imports --------------------------------------------------------------------------------------
def _import(request, import_id) -> ContactImport:
    return get_for_company_or_404(ContactImport, request.company, public_id=import_id)


@company_required
@require_perm("contacts.import")
def import_list(request):
    form = ImportUploadForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        try:
            record = imports.start_import(request.company, form.cleaned_data["file"], by=request.user)
        except ValidationError as error:
            for text in error.messages:
                form.add_error("file", text)
        else:
            return redirect("app:contact_import", import_id=record.public_id)
    history = ContactImport.objects.for_company(request.company).select_related("created_by")[:30]
    return render(
        request,
        "crm/imports/list.html",
        {"form": form, "history": history, "room": services.contact_room(request.company)},
    )


@company_required
@require_perm("contacts.import")
def import_detail(request, import_id):
    record = _import(request, import_id)
    if record.status != ContactImport.Status.UPLOADED:
        return render(request, "crm/imports/progress.html", {"record": record})
    form = ImportMappingForm(
        request.POST or None, record=record, choices=imports.field_choices(request.company)
    )
    if request.method == "POST" and form.is_valid():
        record.mapping = form.cleaned_data["mapping"]
        record.duplicate_rule = form.cleaned_data["duplicate_rule"]
        owner = form.cleaned_data["owner"]
        record.options = {
            "tag_ids": [t.pk for t in form.cleaned_data["tags"]],
            "owner_id": owner.pk if owner else None,
            "stage": form.cleaned_data["stage"],
        }
        record.status = ContactImport.Status.QUEUED
        record.save()
        audit.log(
            "contacts.import_started", request=request, obj=record, changes={"file": record.original_name}
        )
        crm_tasks.queue_import(record)
        messages.success(request, _("The import has started. You can leave this page; it goes on by itself."))
        return redirect("app:contact_import", import_id=record.public_id)
    return render(request, "crm/imports/mapping.html", {"record": record, "form": form})


@company_required
@require_perm("contacts.import")
def import_errors(request, import_id):
    record = _import(request, import_id)
    if not record.error_file:
        raise Http404
    return private_file_response(
        record.error_file,
        filename=record.error_file.name.rsplit("/", 1)[-1],
        content_type="text/csv" if record.error_file.name.endswith(".csv") else "application/octet-stream",
    )


@company_required
@require_perm("contacts.import")
@require_POST
def import_cancel(request, import_id):
    record = _import(request, import_id)
    if record.status == ContactImport.Status.UPLOADED:
        record.file.delete(save=False)
        record.delete()
        messages.success(request, _("The upload is removed."))
    return redirect("app:contact_imports")


# --- Settings: tags -------------------------------------------------------------------------------
@company_required
@require_perm("settings.tags")
def tag_list(request):
    tags = Tag.objects.for_company(request.company).annotate(
        contact_count=Count("contacts", filter=Q(contacts__deleted_at__isnull=True))
    )
    return render_settings(
        request, "crm/settings/tags.html", {"tags": tags, "form": TagForm(company=request.company)}
    )


@company_required
@require_perm("settings.tags")
def tag_save(request, tag_id=None):
    tag = get_for_company_or_404(Tag, request.company, public_id=tag_id) if tag_id else None
    form = TagForm(request.POST or None, company=request.company, instance=tag)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        audit.log(
            "tag.updated" if tag else "tag.created", request=request, obj=saved, changes={"name": saved.name}
        )
        services.contacts_changed(request.company.pk, what="tags")
        messages.success(request, _("The tag is saved."))
        return redirect("app:settings_tags")
    return render_settings(
        request,
        "crm/settings/tag_form.html",
        {"form": form, "tag": tag, "title": tag.name if tag else _("New tag")},
    )


@company_required
@require_perm("settings.tags")
@require_POST
def tag_delete(request, tag_id):
    tag = get_for_company_or_404(Tag, request.company, public_id=tag_id)
    audit.log("tag.deleted", request=request, obj=tag, changes={"name": tag.name})
    tag.delete()
    services.contacts_changed(request.company.pk, what="tags")
    messages.success(request, _("The tag is deleted. Contacts keep everything else."))
    return redirect("app:settings_tags")


# --- Settings: custom fields ----------------------------------------------------------------------
@company_required
@require_perm("settings.fields")
def field_list(request):
    fields = CustomField.objects.for_company(request.company)
    return render_settings(
        request,
        "crm/settings/fields.html",
        {
            "groups": [
                (value, label, [f for f in fields if f.entity == value])
                for value, label in CustomField.Entity.choices
            ]
        },
    )


@company_required
@require_perm("settings.fields")
def field_save(request, field_id=None):
    field = get_for_company_or_404(CustomField, request.company, public_id=field_id) if field_id else None
    initial = (
        {"entity": request.GET.get("for")} if request.GET.get("for") in CustomField.Entity.values else {}
    )
    form = CustomFieldForm(request.POST or None, company=request.company, instance=field, initial=initial)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        audit.log(
            "custom_field.updated" if field else "custom_field.created",
            request=request,
            obj=saved,
            changes={"label": saved.label, "key": saved.key, "type": saved.field_type},
        )
        messages.success(request, _("The field is saved."))
        return redirect("app:settings_fields")
    return render_settings(
        request,
        "crm/settings/field_form.html",
        {"form": form, "field": field, "title": field.label if field else _("New field")},
    )


@company_required
@require_perm("settings.fields")
@require_POST
def field_delete(request, field_id):
    field = get_for_company_or_404(CustomField, request.company, public_id=field_id)
    audit.log(
        "custom_field.deleted", request=request, obj=field, changes={"label": field.label, "key": field.key}
    )
    field.delete()
    messages.success(
        request, _("The field is deleted. Values already saved on records are kept but no longer shown.")
    )
    return redirect("app:settings_fields")
