"""Company settings: roles (system roles + custom roles with a permission grid) and teams."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Prefetch
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts.models import User
from apps.core.access import company_required
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm
from apps.rbac.models import Permission, Role, Team
from apps.rbac.permissions import COMPANY_CODES
from apps.rbac.services import can_edit_role, role_codes

from . import services
from .forms import CompanyRoleForm, TeamForm
from .views import render_settings


def _role(request, role_id) -> Role:
    return get_for_company_or_404(Role, request.company, public_id=role_id)


def _team(request, team_id) -> Team:
    return get_for_company_or_404(Team, request.company, public_id=team_id)


def _apply_errors(form, error: ValidationError) -> None:
    if hasattr(error, "error_dict"):
        for field, errors in error.error_dict.items():
            for item in errors:
                form.add_error(field if field in form.fields else None, item)
    else:
        for text in error.messages:
            form.add_error(None, text)


# --- Roles ----------------------------------------------------------------------------------------
@company_required
@require_perm("settings.roles")
def role_list(request):
    roles = (
        Role.objects.filter(company=request.company)
        .annotate(user_count=Count("users", distinct=True), perm_count=Count("permissions", distinct=True))
        .order_by("-is_system", "name")
    )
    rows = []
    total = len(COMPANY_CODES)
    for role in roles:
        rows.append(
            {
                "role": role,
                "perm_count": total if role.key == "owner" else role.perm_count,
                "editable": can_edit_role(request.user, role),
            }
        )
    return render_settings(request, "company_admin/roles/list.html", {"rows": rows, "total_perms": total})


@company_required
@require_perm("settings.roles")
def role_create(request):
    copy_of = None
    initial = {}
    if request.GET.get("copy"):
        copy_of = get_for_company_or_404(Role, request.company, public_id=request.GET["copy"])
        initial = {
            "name": _("%(name)s (copy)") % {"name": copy_of.display_name},
            "permissions": list(
                Permission.objects.filter(
                    code__in=COMPANY_CODES if copy_of.key == "owner" else role_codes(copy_of)
                )
            ),
        }
    form = CompanyRoleForm(request.POST or None, company=request.company, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            services.create_role(
                request.company,
                name=form.cleaned_data["name"],
                permissions=form.cleaned_data["permissions"],
                by=request.user,
                request=request,
            )
        except ValidationError as error:
            _apply_errors(form, error)
        else:
            messages.success(request, _("The role is created."))
            return redirect("app:settings_roles")
    return render_settings(
        request,
        "company_admin/roles/form.html",
        {"form": form, "title": _("New role"), "copy_of": copy_of, "my_codes": _my_codes(request)},
    )


@company_required
@require_perm("settings.roles")
def role_edit(request, role_id):
    role = _role(request, role_id)
    if role.key == "owner":
        messages.info(request, _("The Owner always has every permission and cannot be changed."))
        return redirect("app:settings_roles")
    if not can_edit_role(request.user, role):
        messages.error(request, _("You cannot change this role."))
        return redirect("app:settings_roles")
    initial = {
        "name": role.display_name if role.is_system else role.name,
        "permissions": list(role.permissions.all()),
    }
    form = CompanyRoleForm(request.POST or None, company=request.company, role=role, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            services.update_role(
                role,
                name=form.cleaned_data["name"],
                permissions=form.cleaned_data["permissions"],
                by=request.user,
                request=request,
            )
        except ValidationError as error:
            _apply_errors(form, error)
        else:
            messages.success(request, _("The role is saved."))
            return redirect("app:settings_roles")
    users = role.users.exclude(status=User.Status.INACTIVE).order_by("full_name")
    return render_settings(
        request,
        "company_admin/roles/form.html",
        {
            "form": form,
            "title": role.display_name,
            "role": role,
            "role_users": users,
            "my_codes": _my_codes(request),
        },
    )


def _my_codes(request) -> list[str] | None:
    """Codes the user may tick (None = all: the Owner)."""
    return None if request.user.is_owner else sorted(request.user.permission_codes())


@company_required
@require_perm("settings.roles")
@require_POST
def role_delete(request, role_id):
    role = _role(request, role_id)
    try:
        services.delete_role(role, by=request.user, request=request)
    except ValidationError as error:
        for text in error.messages:
            messages.error(request, text)
    else:
        messages.success(request, _("The role is deleted."))
    return redirect("app:settings_roles")


# --- Teams ----------------------------------------------------------------------------------------
@company_required
@require_perm("settings.teams")
def team_list(request):
    active = User.objects.exclude(status=User.Status.INACTIVE).order_by("full_name")
    teams = (
        Team.objects.for_company(request.company)
        .select_related("lead")
        .prefetch_related(Prefetch("members", queryset=active))
        .order_by("name")
    )
    return render_settings(request, "company_admin/teams/list.html", {"teams": teams})


@company_required
@require_perm("settings.teams")
def team_create(request):
    form = TeamForm(request.POST or None, company=request.company)
    if request.method == "POST" and form.is_valid():
        team = form.save(commit=False)
        services.save_team(
            team, members=list(form.cleaned_data["members"]), by=request.user, request=request, created=True
        )
        messages.success(request, _("The team is created."))
        return redirect("app:settings_teams")
    return render_settings(request, "company_admin/teams/form.html", {"form": form, "title": _("New team")})


@company_required
@require_perm("settings.teams")
def team_edit(request, team_id):
    team = _team(request, team_id)
    form = TeamForm(request.POST or None, company=request.company, instance=team)
    if request.method == "POST" and form.is_valid():
        team = form.save(commit=False)
        services.save_team(team, members=list(form.cleaned_data["members"]), by=request.user, request=request)
        messages.success(request, _("The team is saved."))
        return redirect("app:settings_teams")
    return render_settings(
        request, "company_admin/teams/form.html", {"form": form, "title": team.name, "team": team}
    )


@company_required
@require_perm("settings.teams")
@require_POST
def team_delete(request, team_id):
    team = _team(request, team_id)
    services.delete_team(team, by=request.user, request=request)
    messages.success(request, _("The team is deleted."))
    return redirect("app:settings_teams")
