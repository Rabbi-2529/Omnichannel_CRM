"""Company admin: users, roles, teams and ownership. The settings pages, tests and (later) the API
use these functions; views only check permissions and forms.

Every change is written to the audit log and pushed live to the company's open pages:
"company.users.changed", "company.roles.changed" or "company.teams.changed" (and
"root.companies.changed" to root, whose company page lists the users).
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.accounts import services as account_services
from apps.accounts.models import User
from apps.companies.models import Company
from apps.core import audit
from apps.core.emails import queue_email
from apps.core.realtime import push_to_company, push_to_root, request_session_check, user_group
from apps.rbac.models import Role, Team
from apps.rbac.services import can_assign_role, can_edit_role, role_codes, role_rank


# --- Live updates ---------------------------------------------------------------------------------
def users_changed(company: Company, what: str = "users") -> None:
    push_to_company(company.pk, "company.users.changed", {"what": what})
    push_to_root("root.companies.changed", {"id": str(company.public_id), "what": what})


def roles_changed(company: Company, role: Role | None = None) -> None:
    push_to_company(company.pk, "company.roles.changed", {})
    if role is not None:  # people with this role get the new permissions on their next page load
        for user_id in role.users.values_list("pk", flat=True):
            request_session_check(user_group(user_id))


def teams_changed(company: Company) -> None:
    push_to_company(company.pk, "company.teams.changed", {})


# --- Seats ----------------------------------------------------------------------------------------
def seats_used(company: Company) -> int:
    """Invited and active users count; deactivated users do not."""
    return company.users.exclude(status=User.Status.INACTIVE).count()


def check_seat(company: Company) -> None:
    """Raise if one more user would go over the plan's user limit. Call inside a transaction
    that has locked the company row, so two admins cannot both take the last seat."""
    from apps.billing.limits import LimitReached, with_hint

    limit = company.limit("max_users")
    if seats_used(company) >= limit:
        raise LimitReached(
            with_hint(
                _("Your plan allows %(limit)s users and all of them are taken. Deactivate someone first.")
                % {"limit": limit}
            )
        )


def _lock(company: Company) -> Company:
    return Company.objects.select_for_update().get(pk=company.pk)


# --- Who may change whom --------------------------------------------------------------------------
def can_manage_user(actor: User, target: User) -> bool:
    """Same company; nobody manages the Owner (except the Owner editing themself through their
    profile); a user manages only people whose role is not above their own."""
    if target.company_id != actor.company_id or target.level != User.Level.COMPANY:
        return False
    if target.is_owner:
        return False
    if actor.is_owner:
        return True
    return role_rank(target.role) <= role_rank(actor.role)


def assignable_roles(actor: User, company: Company):
    """Roles the actor may give, for the role dropdown."""
    roles = Role.objects.filter(company=company).exclude(key="owner").prefetch_related("permissions")
    return [role for role in roles if can_assign_role(actor, role)]


# --- Users ----------------------------------------------------------------------------------------
def add_user(
    company: Company,
    *,
    full_name: str,
    email: str,
    role: Role,
    mobile: str = "",
    teams=(),
    max_open_chats: int = 10,
    password: str | None = None,
    by: User,
    request=None,
) -> User:
    """Add a company user (plan section 3.2). Without a password they get an invite link (72 hours);
    with one they get a welcome email and must change it at first login."""
    email = User.objects.normalize_email(email)
    if not can_assign_role(by, role):
        raise ValidationError({"role": _("You cannot give this role.")})
    with transaction.atomic():
        locked = _lock(company)
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError({"email": _("A user with this email already exists.")})
        check_seat(locked)
        user = User.objects.create_company_user(
            company,
            email,
            full_name,
            role,
            password=password or None,
            mobile=mobile,
            max_open_chats=max_open_chats,
            status=User.Status.ACTIVE if password else User.Status.INVITED,
            must_change_password=bool(password),
            created_by=by,
        )
        user.teams.set([team for team in teams if team.company_id == company.pk])
        audit.log(
            "user.created",
            request=request,
            actor=by,
            obj=user,
            company=company,
            changes={"email": email, "role": role.name, "access": "password" if password else "invite"},
        )
        if password:
            queue_email(
                user.email,
                "welcome",
                {
                    "full_name": user.full_name,
                    "company_name": company.name,
                    "login_url": account_services._absolute(reverse("accounts:login")),
                },
                language=company.language,
            )
        else:
            account_services.send_invite(user, by=by, request=request)
        users_changed(company)
    return user


def update_user(
    user: User, *, full_name: str, mobile: str, role: Role, teams, max_open_chats: int, by: User, request=None
) -> list[str]:
    """Change a user's details, role and teams. Returns the names of the changed fields."""
    if not can_manage_user(by, user):
        raise ValidationError(_("You cannot change this user."))
    if role.pk != user.role_id and not can_assign_role(by, role):
        raise ValidationError({"role": _("You cannot give this role.")})
    if user.pk == by.pk and role.pk != user.role_id:
        raise ValidationError({"role": _("You cannot change your own role.")})

    before = {
        "full_name": user.full_name,
        "mobile": user.mobile,
        "role": user.role.name if user.role else "",
        "max_open_chats": user.max_open_chats,
        "teams": sorted(user.teams.values_list("name", flat=True)),
    }
    team_list = [team for team in teams if team.company_id == user.company_id]
    with transaction.atomic():
        user.full_name = full_name
        user.mobile = mobile
        user.role = role
        user.max_open_chats = max_open_chats
        user.save(update_fields=["full_name", "mobile", "role", "max_open_chats", "updated_at"])
        user.teams.set(team_list)
        after = {
            "full_name": full_name,
            "mobile": mobile,
            "role": role.name,
            "max_open_chats": max_open_chats,
            "teams": sorted(team.name for team in team_list),
        }
        changes = {key: [before[key], after[key]] for key in before if before[key] != after[key]}
        if changes:
            audit.log(
                "user.updated", request=request, actor=by, obj=user, company=user.company_id, changes=changes
            )
            users_changed(user.company)
        if "role" in changes:
            request_session_check(user_group(user.pk))
            if hasattr(user, "_perm_codes"):
                del user._perm_codes
    return list(changes)


def deactivate_company_user(user: User, *, reassign_to: User | None = None, by: User, request=None) -> dict:
    """Block a user at once (their open pages are logged out) and hand their open work to
    `reassign_to`, or leave it unassigned. Their history stays. Returns what was handed over."""
    if user.pk == by.pk:
        raise ValidationError(_("You cannot deactivate yourself."))
    if not can_manage_user(by, user):
        raise ValidationError(_("You cannot change this user."))
    if reassign_to is not None and (
        reassign_to.company_id != user.company_id
        or reassign_to.status != User.Status.ACTIVE
        or reassign_to.pk == user.pk
    ):
        raise ValidationError({"reassign_to": _("Choose an active user of this company.")})

    from apps.crm.services import reassign_work

    with transaction.atomic():
        moved = reassign_work(user, reassign_to, by=by)
        from apps.inbox.services import hand_over_conversations

        moved["conversations"] = hand_over_conversations(user, reassign_to)
        account_services.deactivate_user(user, by=by, request=request)
        if any(moved.values()):
            audit.log(
                "user.work_reassigned",
                request=request,
                actor=by,
                obj=user,
                company=user.company_id,
                changes={"to": reassign_to.email if reassign_to else None, **moved},
            )
        Team.objects.filter(company_id=user.company_id, lead=user).update(lead=None)
        users_changed(user.company)
    return moved


def activate_company_user(user: User, *, by: User, request=None) -> User:
    """Let a deactivated user in again (needs a free seat). Someone who never chose a password
    goes back to "invited" and gets a new invite link."""
    if not can_manage_user(by, user):
        raise ValidationError(_("You cannot change this user."))
    if user.status != User.Status.INACTIVE:
        raise ValidationError(_("This user is not deactivated."))
    with transaction.atomic():
        check_seat(_lock(user.company))
        user.status = User.Status.ACTIVE if user.has_usable_password() else User.Status.INVITED
        user.save(update_fields=["status", "updated_at"])
        audit.log("user.activated", request=request, actor=by, obj=user, company=user.company_id)
        if user.status == User.Status.INVITED:
            account_services.send_invite(user, by=by, request=request)
        users_changed(user.company)
    return user


def send_access_email(user: User, *, by: User, request=None) -> str:
    """Invited user: a new invite link. Active user: a password reset link. Returns which."""
    if not can_manage_user(by, user) and user.pk != by.pk:
        raise ValidationError(_("You cannot change this user."))
    if user.status == User.Status.INVITED:
        account_services.send_invite(user, by=by, request=request)
        return "invite"
    if user.status == User.Status.ACTIVE:
        account_services.send_password_reset_link(user, by=by, request=request)
        return "reset"
    raise ValidationError(_("This user is deactivated."))


@transaction.atomic
def transfer_ownership(company: Company, new_owner: User, *, by: User, request=None) -> None:
    """The Owner hands the company to another active user. The old Owner becomes an Admin."""
    if not by.is_owner or by.company_id != company.pk:
        raise ValidationError(_("Only the owner can transfer the company."))
    if (
        new_owner.company_id != company.pk
        or new_owner.status != User.Status.ACTIVE
        or new_owner.is_owner
        or new_owner.level != User.Level.COMPANY
    ):
        raise ValidationError({"new_owner": _("Choose an active user of this company.")})
    roles = {role.key: role for role in Role.objects.filter(company=company, key__in=["owner", "admin"])}
    User.objects.filter(pk=by.pk).update(is_owner=False, role=roles["admin"])
    User.objects.filter(pk=new_owner.pk).update(is_owner=True, role=roles["owner"])
    audit.log(
        "company.ownership_transferred",
        request=request,
        actor=by,
        obj=company,
        changes={"from": by.email, "to": new_owner.email},
    )
    for user_id in (by.pk, new_owner.pk):
        request_session_check(user_group(user_id))
    users_changed(company, "owner")


# --- Roles ----------------------------------------------------------------------------------------
def _check_role_codes(actor: User, codes: set[str]) -> None:
    if actor.is_owner:
        return
    extra = set(codes) - set(actor.permission_codes())
    if extra:
        raise ValidationError({"permissions": _("You can only give permissions you have yourself.")})


def create_role(company: Company, *, name: str, permissions, by: User, request=None) -> Role:
    codes = {p.code for p in permissions}
    _check_role_codes(by, codes)
    with transaction.atomic():
        role = Role.objects.create(company=company, name=name, is_system=False)
        role.permissions.set(permissions)
        audit.log(
            "role.created",
            request=request,
            actor=by,
            obj=role,
            company=company,
            changes={"permissions": sorted(codes)},
        )
        roles_changed(company)
    return role


def update_role(role: Role, *, name: str, permissions, by: User, request=None) -> None:
    if not can_edit_role(by, role):
        raise ValidationError(_("You cannot change this role."))
    before = sorted(role_codes(role))
    codes = {p.code for p in permissions}
    # A non-owner may keep codes the role already had even if they lack them, but not add new ones.
    _check_role_codes(by, codes - set(before))
    with transaction.atomic():
        if not role.is_system and name != role.name:
            role.name = name
            role.save(update_fields=["name", "updated_at"])
        role.permissions.set(permissions)
        after = sorted(codes)
        if before != after:
            audit.log(
                "role.updated",
                request=request,
                actor=by,
                obj=role,
                company=role.company_id,
                changes={"permissions": [before, after]},
            )
        roles_changed(role.company, role)


def delete_role(role: Role, *, by: User, request=None) -> None:
    if role.is_system:
        raise ValidationError(_("System roles cannot be deleted."))
    if not can_edit_role(by, role):
        raise ValidationError(_("You cannot change this role."))
    if role.users.exists():
        raise ValidationError(_("Give the people with this role another role first."))
    company = role.company
    audit.log("role.deleted", request=request, actor=by, obj=role, company=company)
    role.delete()
    roles_changed(company)


# --- Teams ----------------------------------------------------------------------------------------
def save_team(team: Team, *, members, by: User, request=None, created: bool = False) -> Team:
    """Save a team (already filled by TeamForm). The lead is always a member."""
    members = [m for m in members if m.company_id == team.company_id]
    if team.lead_id and team.lead not in members:
        members.append(team.lead)
    with transaction.atomic():
        team.save()
        team.members.set(members)
        audit.log(
            "team.created" if created else "team.updated",
            request=request,
            actor=by,
            obj=team,
            company=team.company_id,
            changes={"name": team.name, "members": sorted(m.email for m in members)},
        )
        teams_changed(team.company)
    return team


def delete_team(team: Team, *, by: User, request=None) -> None:
    company = team.company
    audit.log(
        "team.deleted", request=request, actor=by, obj=team, company=company, changes={"name": team.name}
    )
    team.delete()
    teams_changed(company)
