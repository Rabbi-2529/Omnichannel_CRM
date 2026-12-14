"""Root panel: root staff and root roles."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.accounts import services as account_services
from apps.accounts.models import User
from apps.core import audit
from apps.core.access import root_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.realtime import push_to_root, request_session_check, user_group
from apps.rbac.decorators import require_perm
from apps.rbac.models import Role

from .forms import RootRoleForm, RootUserForm, root_roles


def _root_user(user_id) -> User:
    return get_object_or_404(User.objects.select_related("role"), public_id=user_id, level=User.Level.ROOT)


def _root_role(role_id) -> Role:
    return get_object_or_404(Role, public_id=role_id, company__isnull=True)


def _errors_to_messages(request, error: ValidationError) -> None:
    for text in error.messages:
        messages.error(request, text)


# --- Staff ----------------------------------------------------------------------------------------
@root_required
@require_perm("root.staff.manage")
def staff_list(request):
    if is_datatable_request(request):
        return datatable_response(
            request,
            User.objects.filter(level=User.Level.ROOT).select_related("role"),
            columns=["full_name", "role__name", "status", "last_seen_at", None],
            search=lambda qs, term: qs.filter(
                Q(full_name__icontains=term) | Q(email__icontains=term) | Q(mobile__icontains=term)
            ),
            row_template="root/staff/_row.html",
            default_order=["full_name"],
        )
    return render(request, "root/staff/list.html", {"tab": "staff"})


@root_required
@require_perm("root.staff.manage")
def staff_add(request):
    form = RootUserForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            user = account_services.invite_root_user(
                full_name=data["full_name"],
                email=data["email"],
                mobile=data["mobile"],
                role=data["role"],
                by=request.user,
                request=request,
            )
        except ValidationError as error:
            for field, errors in error.error_dict.items():
                for item in errors:
                    form.add_error(field if field in form.fields else None, item)
        else:
            messages.success(request, _("%(email)s got an invite email.") % {"email": user.email})
            return redirect("root:staff")
    return render(request, "root/staff/form.html", {"form": form, "title": _("Add root staff")})


@root_required
@require_perm("root.staff.manage")
def staff_edit(request, user_id):
    member = _root_user(user_id)
    initial = {
        "full_name": member.full_name,
        "email": member.email,
        "mobile": member.mobile,
        "role": member.role,
    }
    form = RootUserForm(request.POST or None, user=member, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            with transaction.atomic():
                changed = [f for f in ("full_name", "mobile") if getattr(member, f) != data[f]]
                if changed:
                    for field in changed:
                        setattr(member, field, data[field])
                    member.save(update_fields=[*changed, "updated_at"])
                    audit.log("root_user.updated", request=request, obj=member, changes={"fields": changed})
                account_services.change_root_role(member, data["role"], by=request.user, request=request)
        except ValidationError as error:
            for field, errors in error.error_dict.items():
                for item in errors:
                    form.add_error(field if field in form.fields else None, item)
        else:
            account_services.push_to_root_staff_changed()
            messages.success(request, _("Saved."))
            return redirect("root:staff")
    return render(
        request, "root/staff/form.html", {"form": form, "title": member.full_name, "member": member}
    )


@root_required
@require_perm("root.staff.manage")
@require_POST
def staff_status(request, user_id):
    member = _root_user(user_id)
    active = request.POST.get("action") == "activate"
    try:
        account_services.set_root_user_active(member, active, by=request.user, request=request)
    except ValidationError as error:
        _errors_to_messages(request, error)
    else:
        if active:
            messages.success(request, _("%(name)s can log in again.") % {"name": member.full_name})
        else:
            messages.success(
                request,
                _("%(name)s is deactivated and was logged out everywhere.") % {"name": member.full_name},
            )
    return redirect("root:staff")


@root_required
@require_perm("root.staff.manage")
@require_POST
def staff_access(request, user_id):
    member = _root_user(user_id)
    if member.status == User.Status.INVITED:
        account_services.send_invite(member, by=request.user, request=request)
        messages.success(request, _("A new invite link was sent to %(email)s.") % {"email": member.email})
    elif member.status == User.Status.ACTIVE:
        account_services.send_password_reset_link(member, by=request.user, request=request)
        messages.success(request, _("A password reset link was sent to %(email)s.") % {"email": member.email})
    else:
        messages.error(request, _("This user is deactivated."))
    return redirect("root:staff")


# --- Root roles -----------------------------------------------------------------------------------
def _roles_changed(role=None):
    push_to_root("root.staff.changed", {})
    if role is not None:  # people with this role: open pages pick up the new permissions on next load
        for user_id in role.users.values_list("pk", flat=True):
            request_session_check(user_group(user_id))


@root_required
@require_perm("root.staff.manage")
def role_list(request):
    roles = root_roles().annotate(user_count=Count("users")).prefetch_related("permissions")
    return render(request, "root/staff/roles.html", {"roles": roles, "tab": "roles"})


@root_required
@require_perm("root.staff.manage")
def role_create(request):
    form = RootRoleForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        role = form.save(commit=False)
        role.company = None
        role.save()
        form.save_m2m()
        audit.log("root_role.created", request=request, obj=role, changes={"permissions": _codes(role)})
        _roles_changed()
        messages.success(request, _("The role is created."))
        return redirect("root:roles")
    return render(request, "root/staff/role_form.html", {"form": form, "title": _("New root role")})


@root_required
@require_perm("root.staff.manage")
def role_edit(request, role_id):
    role = _root_role(role_id)
    if role.key == "super_admin":
        messages.info(request, _("Super Admin always has every root permission and cannot be changed."))
        return redirect("root:roles")
    form = RootRoleForm(request.POST or None, instance=role)
    if role.is_system:
        form.fields["name"].disabled = True
    if request.method == "POST" and form.is_valid():
        before = _codes(role)
        form.save()
        audit.log(
            "root_role.updated", request=request, obj=role, changes={"permissions": [before, _codes(role)]}
        )
        _roles_changed(role)
        messages.success(request, _("The role is saved."))
        return redirect("root:roles")
    return render(
        request, "root/staff/role_form.html", {"form": form, "title": role.display_name, "role": role}
    )


@root_required
@require_perm("root.staff.manage")
@require_POST
def role_delete(request, role_id):
    role = _root_role(role_id)
    if role.is_system:
        messages.error(request, _("System roles cannot be deleted."))
    elif role.users.exists():
        messages.error(request, _("Give the people with this role another role first."))
    else:
        audit.log("root_role.deleted", request=request, obj=role)
        role.delete()
        _roles_changed()
        messages.success(request, _("The role is deleted."))
    return redirect("root:roles")


def _codes(role) -> list[str]:
    return sorted(role.permissions.values_list("code", flat=True))
