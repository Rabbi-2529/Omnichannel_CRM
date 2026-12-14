"""Root panel: companies (list, create with owner, page, edit, plan, subscription, status, users)."""

import contextlib
import datetime as dt

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts import impersonation
from apps.accounts import services as account_services
from apps.accounts.models import User
from apps.companies import services
from apps.companies.models import LIMIT_LABELS, Company, Plan, Subscription
from apps.core import platform
from apps.core.access import root_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.models import AuditLog
from apps.rbac.decorators import require_perm

from .forms import CompanyCreateForm, CompanyEditForm, CompanyPlanForm, ReasonForm, SubscriptionForm


def _company(company_id) -> Company:
    return get_object_or_404(Company.objects.select_related("plan", "created_by"), public_id=company_id)


def _form_errors_from(error: ValidationError, form) -> None:
    """Put a service's ValidationError on the form (field errors where the field exists)."""
    if hasattr(error, "error_dict"):
        for field, errors in error.error_dict.items():
            target = field if field in form.fields else None
            for item in errors:
                form.add_error(target, item)
    else:
        for item in error.messages:
            form.add_error(None, item)


# --- List -----------------------------------------------------------------------------------------
def _companies_queryset():
    latest = Subscription.objects.filter(company=OuterRef("pk")).order_by("-starts_at", "-id")
    return Company.objects.select_related("plan").annotate(
        user_count=Count("users", filter=~Q(users__status=User.Status.INACTIVE), distinct=True),
        sub_ends_at=Subquery(latest.values("ends_at")[:1]),
        sub_status=Subquery(latest.values("status")[:1]),
        owner_email=Subquery(
            User.objects.filter(company=OuterRef("pk"), is_owner=True)
            .order_by("date_joined")
            .values("email")[:1]
        ),
    )


def _search_companies(queryset, term):
    owner_match = User.objects.filter(company=OuterRef("pk"), is_owner=True, email__icontains=term)
    return queryset.filter(
        Q(name__icontains=term)
        | Q(slug__icontains=term)
        | Q(email__icontains=term)
        | Q(phone__icontains=term)
        | Q(Exists(owner_match))
    )


def _filter_companies(queryset, params):
    status = params.get("status", "")
    if status in Company.Status.values:
        queryset = queryset.filter(status=status)
    if params.get("plan"):
        queryset = queryset.filter(plan__code=params["plan"])
    return queryset


# Sort field of each column of root/companies/list.html (None = does not sort).
COMPANY_COLUMNS = ["name", "plan__name", "status", "user_count", "sub_ends_at", "created_at", None]


@root_required
@require_perm("root.companies.view")
def company_list(request):
    if is_datatable_request(request):
        return datatable_response(
            request,
            _companies_queryset(),
            columns=COMPANY_COLUMNS,
            search=_search_companies,
            filters=_filter_companies,
            row_template="root/companies/_row.html",
            row_attrs=lambda c: {"data-href": reverse("root:company_detail", args=[c.public_id])},
            default_order=["-created_at"],
        )
    counts = dict(Company.objects.values_list("status").annotate(n=Count("id")))
    context = {
        "q": request.GET.get("q", "").strip(),
        "status": request.GET.get("status", ""),
        "plan_code": request.GET.get("plan", ""),
        "plans": Plan.objects.all(),
        "status_tabs": [("", _("All"), sum(counts.values()))]
        + [(value, label, counts.get(value, 0)) for value, label in Company.Status.choices],
    }
    return render(request, "root/companies/list.html", context)


# --- Create ---------------------------------------------------------------------------------------
@root_required
@require_perm("root.companies.create")
def company_create(request):
    form = CompanyCreateForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        ends_at = None
        if data["status"] == "active" and data.get("ends_at"):
            ends_at = services.end_of_day(data["ends_at"], data["timezone"])
        try:
            company = services.create_company(
                name=data["name"],
                slug=data["slug"] or None,
                email=data["email"],
                phone=data["phone"],
                business_type=data["business_type"],
                address=data["address"],
                country=data["country"],
                timezone_name=data["timezone"],
                language=data["language"],
                plan=data["plan"],
                status=data["status"],
                trial_days=data.get("trial_days") or None,
                ends_at=ends_at,
                root_notes=data["root_notes"],
                limit_overrides={"max_users": data["max_users"]} if data.get("max_users") else None,
                owner=services.OwnerData(
                    full_name=data["owner_name"],
                    email=data["owner_email"],
                    mobile=data["owner_mobile"],
                    password=data["owner_password"] if data["owner_access"] == "password" else None,
                ),
                send_welcome=data["send_welcome"],
                created_by=request.user,
                request=request,
            )
        except ValidationError as error:
            _form_errors_from(error, form)
        else:
            if data.get("logo"):
                company.logo = data["logo"]
                company.save(update_fields=["logo", "updated_at"])
            if not data["send_welcome"]:
                messages.success(request, _("The company is created. No email was sent to the owner."))
            elif data["owner_access"] == "password":
                messages.success(request, _("The company is created. The owner got a welcome email."))
            else:
                messages.success(
                    request, _("The company is created. The owner got an email to choose a password.")
                )
            return redirect("root:company_detail", company_id=company.public_id)
    return render(request, "root/companies/create.html", {"form": form})


# --- Company page ---------------------------------------------------------------------------------
@root_required
@require_perm("root.companies.view")
def company_detail(request, company_id):
    from apps.billing import limits

    company = _company(company_id)
    users = company.users.select_related("role").order_by("-is_owner", "status", "full_name")
    # The same numbers the limits are checked against (Phase 10): messages sent this month, files kept.
    usage = []
    for meter in limits.meters(company):
        used, limit = meter.used, meter.limit
        if meter.is_bytes:
            used, limit = -(-used // limits.MB), company.limit("storage_mb")  # MB, rounded up
        usage.append(
            {
                "label": LIMIT_LABELS[meter.key] if meter.key != "monthly_messages" else meter.label,
                "used": used,
                "limit": limit,
                "percent": meter.percent,
                "overridden": meter.key in company.limit_overrides,
            }
        )

    retention = platform.value("closed_retention_days")
    context = {
        "c": company,
        "users": users,
        "usage": usage,
        "subscription": company.current_subscription,
        "subscriptions": company.subscriptions.select_related("plan", "created_by")[:12],
        "invoices": company.invoices.select_related("plan")[:10],
        "can_bill": request.user.can("root.billing.manage"),
        "audit": AuditLog.objects.filter(company=company).select_related("actor", "impersonator")[:12],
        "deletion_date": company.deletion_date(retention),
        "retention_days": retention,
        "suspend_form": ReasonForm(),
        "can_log_in": company.can_log_in,
    }
    if request.user.can("root.companies.close"):
        from apps.ops.models import DataExport

        context["exports"] = list(
            DataExport.objects.filter(company=company).select_related("requested_by")[:4]
        )
        context["export_busy"] = any(e.is_busy for e in context["exports"])
    return render(request, "root/companies/detail.html", context)


@root_required
@require_perm("root.companies.edit")
def company_edit(request, company_id):
    company = _company(company_id)
    form = CompanyEditForm(request.POST or None, request.FILES or None, instance=company)
    before = {name: getattr(company, name) for name in form.fields}
    if request.method == "POST" and form.is_valid():
        form.save()
        services.update_company(company, form.changed_data, before, by=request.user, request=request)
        messages.success(request, _("The company details are saved."))
        return redirect("root:company_detail", company_id=company.public_id)
    return render(
        request,
        "root/companies/form.html",
        {"c": company, "form": form, "title": _("Edit details"), "icon": "ti-edit", "multipart": True},
    )


@root_required
@require_perm("root.companies.edit")
def company_plan(request, company_id):
    company = _company(company_id)
    form = CompanyPlanForm(request.POST or None, company=company)
    if request.method == "POST" and form.is_valid():
        try:
            services.change_plan(
                company, form.cleaned_data["plan"], form.limit_overrides(), by=request.user, request=request
            )
        except ValidationError as error:
            _form_errors_from(error, form)
        else:
            messages.success(request, _("The plan and limits are saved."))
            return redirect("root:company_detail", company_id=company.public_id)
    plan_limits = {
        str(p.pk): {name: getattr(p, name) for name in Plan.LIMIT_FIELDS}
        for p in form.fields["plan"].queryset
    }
    return render(
        request,
        "root/companies/plan.html",
        {
            "c": company,
            "form": form,
            "plan_limits": plan_limits,
            "limit_form_fields": [form[f"limit_{name}"] for name in Plan.LIMIT_FIELDS],
        },
    )


@root_required
@require_perm("root.companies.edit")
def company_subscription(request, company_id):
    company = _company(company_id)
    current = company.current_subscription

    if request.method == "POST" and request.POST.get("extend"):
        return _quick_extend(request, company, current)

    initial = {"kind": "trial" if current and current.is_trial else "paid"}
    if current is not None:
        initial["price"] = current.price if not current.is_trial else company.plan.price_monthly
        if current.ends_at:
            initial["ends_at"] = timezone.localtime(current.ends_at).date()
    form = SubscriptionForm(request.POST or None, company=company, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        ends_at = services.end_of_day(data["ends_at"], company.timezone) if data.get("ends_at") else None
        try:
            services.set_subscription(
                company,
                kind=data["kind"],
                ends_at=ends_at,
                price=data.get("price"),
                note=data.get("note", ""),
                by=request.user,
                request=request,
            )
        except ValidationError as error:
            _form_errors_from(error, form)
        else:
            messages.success(request, _("The subscription is saved."))
            return redirect("root:company_detail", company_id=company.public_id)
    return render(
        request,
        "root/companies/subscription.html",
        {"c": company, "form": form, "subscription": current},
    )


def _quick_extend(request, company, current):
    """The "+30 days" / "+1 year" buttons: extend from the current end date (or today)."""
    try:
        days = int(request.POST.get("extend"))
    except (TypeError, ValueError):
        days = 0
    if days not in (30, 365):
        messages.error(request, _("Choose 30 days or one year."))
        return redirect("root:company_subscription", company_id=company.public_id)
    now = timezone.now()
    start = current.ends_at if current is not None and current.ends_at and current.ends_at > now else now
    new_end = services.end_of_day((start + dt.timedelta(days=days)).date(), company.timezone)
    kind = "trial" if current is not None and current.is_trial else "paid"
    services.set_subscription(
        company,
        kind=kind,
        ends_at=new_end,
        price=current.price if current is not None and kind == "paid" else None,
        by=request.user,
        request=request,
    )
    messages.success(
        request,
        _("The subscription now ends on %(date)s.")
        % {"date": timezone.localtime(new_end).strftime("%d %b %Y")},
    )
    return redirect("root:company_detail", company_id=company.public_id)


# --- Status ---------------------------------------------------------------------------------------
STATUS_ACTIONS = {
    "suspend": "root.companies.suspend",
    "activate": "root.companies.suspend",
    "close": "root.companies.close",
    "restore": "root.companies.close",
}


@root_required
@require_perm("root.companies.view")
@require_POST
def company_status(request, company_id):
    company = _company(company_id)
    action = request.POST.get("action", "")
    if action not in STATUS_ACTIONS:
        messages.error(request, _("Unknown action."))
        return redirect("root:company_detail", company_id=company.public_id)
    if not request.user.can(STATUS_ACTIONS[action]):
        raise PermissionDenied
    form = ReasonForm(request.POST)
    reason = form.cleaned_data["reason"] if form.is_valid() else ""
    S = Company.Status
    try:
        if action == "suspend":
            if company.status in (S.SUSPENDED, S.CLOSED):
                raise ValidationError(_("This company is already suspended or closed."))
            services.set_company_status(company, S.SUSPENDED, by=request.user, request=request, reason=reason)
            messages.success(request, _("The company is suspended. Its users were logged out."))
        elif action == "activate":
            if company.status != S.SUSPENDED:
                raise ValidationError(_("Only a suspended company can be activated."))
            services.reactivate_company(company, by=request.user, request=request)
            messages.success(request, _("The company is active again."))
        elif action == "close":
            if company.status == S.CLOSED:
                raise ValidationError(_("This company is already closed."))
            if request.POST.get("export") == "1":
                from apps.ops import exports

                with contextlib.suppress(exports.ExportBusy):  # one is already being made
                    exports.request_export(company, by=request.user, by_root=True)
            services.set_company_status(company, S.CLOSED, by=request.user, request=request, reason=reason)
            messages.success(
                request,
                _("The company is closed. Its data is deleted after %(days)s days unless you restore it.")
                % {"days": platform.value("closed_retention_days")},
            )
        else:
            if company.status != S.CLOSED:
                raise ValidationError(_("Only a closed company can be restored."))
            services.reactivate_company(company, by=request.user, request=request)
            messages.success(request, _("The company is restored."))
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    return redirect("root:company_detail", company_id=company.public_id)


# --- Users of a company ---------------------------------------------------------------------------
def _company_user(company, user_id) -> User:
    return get_object_or_404(User.objects.select_related("company"), public_id=user_id, company=company)


@root_required
@require_perm("root.companies.edit")
@require_POST
def company_user_access(request, company_id, user_id):
    """Send a password reset link (active user) or a new invite link (invited user)."""
    company = _company(company_id)
    user = _company_user(company, user_id)
    if user.status == User.Status.INVITED:
        account_services.send_invite(user, by=request.user, request=request)
        messages.success(request, _("A new invite link was sent to %(email)s.") % {"email": user.email})
    elif user.status == User.Status.ACTIVE:
        account_services.send_password_reset_link(user, by=request.user, request=request)
        messages.success(request, _("A password reset link was sent to %(email)s.") % {"email": user.email})
    else:
        messages.error(request, _("This user is deactivated."))
    return redirect("root:company_detail", company_id=company.public_id)


@root_required
@require_perm("root.companies.login_as")
@require_POST
def company_login_as(request, company_id, user_id):
    company = _company(company_id)
    user = _company_user(company, user_id)
    problem = impersonation.problem_with(request.user, user)
    if problem:
        messages.error(request, problem)
        return redirect("root:company_detail", company_id=company.public_id)
    impersonation.start(request, user)
    messages.warning(
        request,
        _("You are now logged in as %(name)s of %(company)s. Everything you do is recorded with your name.")
        % {"name": user.full_name, "company": company.name},
    )
    return redirect("app:dashboard")
