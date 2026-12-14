"""Company settings: users (plan section 3.2)."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.core.access import company_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm
from apps.rbac.models import Role, Team

from . import services
from .forms import CompanyUserForm, DeactivateUserForm
from .views import render_settings

USER_COLUMNS = ["full_name", "role__name", None, "status", "last_seen_at", None]


def _user(request, user_id) -> User:
    return get_for_company_or_404(User.objects.select_related("role"), request.company, public_id=user_id)


def _form_errors(form, error: ValidationError) -> None:
    if hasattr(error, "error_dict"):
        for field, errors in error.error_dict.items():
            for item in errors:
                form.add_error(field if field in form.fields else None, item)
    else:
        for text in error.messages:
            form.add_error(None, text)


def _filter_users(queryset, params):
    status = params.get("status", "")
    if status in User.Status.values:
        queryset = queryset.filter(status=status)
    role = params.get("role", "")
    if role:
        queryset = queryset.filter(role__public_id=role) if _is_uuid(role) else queryset.none()
    team = params.get("team", "")
    if team:
        queryset = queryset.filter(teams__public_id=team) if _is_uuid(team) else queryset.none()
    return queryset


def _is_uuid(value: str) -> bool:
    import uuid

    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


@company_required
@require_perm("settings.users")
def user_list(request):
    company = request.company
    if is_datatable_request(request):
        return datatable_response(
            request,
            User.objects.filter(company=company).select_related("role").prefetch_related("teams"),
            columns=USER_COLUMNS,
            search=lambda qs, term: qs.filter(
                Q(full_name__icontains=term) | Q(email__icontains=term) | Q(mobile__icontains=term)
            ),
            filters=_filter_users,
            row_template="company_admin/users/_row.html",
            default_order=["full_name"],
            context={"manageable": _manageable_ids(request)},
        )
    used, limit = services.seats_used(company), company.limit("max_users")
    return render_settings(
        request,
        "company_admin/users/list.html",
        {
            "seats_used": used,
            "seats_limit": limit,
            "seats_full": used >= limit,
            "roles": Role.objects.filter(company=company).order_by("name"),
            "teams": Team.objects.for_company(company).order_by("name"),
            "statuses": User.Status.choices,
            "filters": {k: request.GET.get(k, "") for k in ("status", "role", "team", "q")},
        },
    )


def _manageable_ids(request) -> set:
    users = User.objects.filter(company=request.company).select_related("role")
    return {u.pk for u in users if services.can_manage_user(request.user, u)}


@company_required
@require_perm("settings.users")
def user_add(request):
    company = request.company
    roles = services.assignable_roles(request.user, company)
    agent = next((r for r in roles if r.key == "agent"), roles[0] if roles else None)
    form = CompanyUserForm(
        request.POST or None, company=company, roles=roles, initial={"role": agent.pk if agent else None}
    )
    used, limit = services.seats_used(company), company.limit("max_users")
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        password = data["password"] if data["access"] == CompanyUserForm.ACCESS_PASSWORD else None
        try:
            user = services.add_user(
                company,
                full_name=data["full_name"],
                email=data["email"],
                mobile=data["mobile"],
                role=data["role"],
                teams=data["teams"],
                max_open_chats=data["max_open_chats"],
                password=password,
                by=request.user,
                request=request,
            )
        except ValidationError as error:
            _form_errors(form, error)
        else:
            if password:
                messages.success(
                    request, _("%(name)s is added and got a welcome email.") % {"name": user.full_name}
                )
            else:
                messages.success(request, _("%(email)s got an invite email.") % {"email": user.email})
            return redirect("app:settings_users")
    return render_settings(
        request,
        "company_admin/users/form.html",
        {
            "form": form,
            "title": _("Add user"),
            "seats_used": used,
            "seats_limit": limit,
            "seats_full": used >= limit,
        },
    )


@company_required
@require_perm("settings.users")
def user_edit(request, user_id):
    member = _user(request, user_id)
    if not services.can_manage_user(request.user, member):
        messages.error(request, _("You cannot change this user."))
        return redirect("app:settings_users")
    roles = services.assignable_roles(request.user, request.company)
    initial = {
        "full_name": member.full_name,
        "email": member.email,
        "mobile": member.mobile,
        "role": member.role_id,
        "teams": list(member.teams.values_list("pk", flat=True)),
        "max_open_chats": member.max_open_chats,
    }
    form = CompanyUserForm(
        request.POST or None, company=request.company, roles=roles, user=member, initial=initial
    )
    if member.pk == request.user.pk:
        form.fields["role"].disabled = True
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            changed = services.update_user(
                member,
                full_name=data["full_name"],
                mobile=data["mobile"],
                role=data["role"],
                teams=data["teams"],
                max_open_chats=data["max_open_chats"],
                by=request.user,
                request=request,
            )
        except ValidationError as error:
            _form_errors(form, error)
        else:
            messages.success(request, _("Saved.") if changed else _("Nothing changed."))
            return redirect("app:settings_users")
    return render_settings(
        request,
        "company_admin/users/form.html",
        {
            "form": form,
            "title": member.full_name,
            "member": member,
            "deactivate_form": DeactivateUserForm(target=member) if member.pk != request.user.pk else None,
        },
    )


@company_required
@require_perm("settings.users")
@require_POST
def user_status(request, user_id):
    member = _user(request, user_id)
    action = request.POST.get("action")
    try:
        if action == "activate":
            services.activate_company_user(member, by=request.user, request=request)
            messages.success(request, _("%(name)s can log in again.") % {"name": member.full_name})
        elif action == "deactivate":
            form = DeactivateUserForm(request.POST, target=member)
            if not form.is_valid():
                for errors in form.errors.values():
                    for text in errors:
                        messages.error(request, text)
                return redirect("app:settings_user_edit", user_id=member.public_id)
            moved = services.deactivate_company_user(
                member, reassign_to=form.cleaned_data["reassign_to"], by=request.user, request=request
            )
            text = _("%(name)s is deactivated and was logged out everywhere.") % {"name": member.full_name}
            if any(moved.values()):
                text += " " + _("%(tasks)s open tasks and %(contacts)s contacts were handed over.") % moved
            messages.success(request, text)
        else:
            messages.error(request, _("Unknown action."))
    except ValidationError as error:
        for text in error.messages:
            messages.error(request, text)
    return redirect("app:settings_users")


@company_required
@require_perm("settings.users")
@require_POST
def user_access(request, user_id):
    member = _user(request, user_id)
    try:
        sent = services.send_access_email(member, by=request.user, request=request)
    except ValidationError as error:
        for text in error.messages:
            messages.error(request, text)
    else:
        if sent == "invite":
            messages.success(request, _("A new invite link was sent to %(email)s.") % {"email": member.email})
        else:
            messages.success(
                request, _("A password reset link was sent to %(email)s.") % {"email": member.email}
            )
    return redirect("app:settings_users")
