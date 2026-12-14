from django.db import transaction

from .permissions import (
    ALL_PERMISSIONS,
    COMPANY,
    COMPANY_CODES,
    COMPANY_ROLE_RANK,
    DEFAULT_COMPANY_ROLES,
    DEFAULT_ROOT_ROLES,
    ROOT,
    ROOT_CODES,
)


@transaction.atomic
def sync_permissions() -> dict:
    """Make the Permission table match permissions.py, give Owner / Super Admin roles every code
    of their level, and create the default root roles if missing."""
    from .models import Permission, Role

    existing = {p.code: p for p in Permission.objects.all()}
    created = updated = 0
    new_codes = []
    for order, definition in enumerate(ALL_PERMISSIONS):
        values = {
            "label": str(definition.label),
            "group": str(definition.group),
            "level": definition.level,
            "sort_order": order,
        }
        perm = existing.pop(definition.code, None)
        if perm is None:
            Permission.objects.create(code=definition.code, **values)
            created += 1
            new_codes.append(definition.code)
        elif any(getattr(perm, k) != v for k, v in values.items()):
            Permission.objects.filter(pk=perm.pk).update(**values)
            updated += 1
    removed = len(existing)
    if existing:
        Permission.objects.filter(code__in=list(existing)).delete()

    get_or_create_root_roles()
    company_perms = list(Permission.objects.filter(level=COMPANY))
    root_perms = list(Permission.objects.filter(level=ROOT))
    for role in Role.objects.filter(key="owner", company__isnull=False):
        role.permissions.set(company_perms)
    for role in Role.objects.filter(key="super_admin", company__isnull=True):
        role.permissions.set(root_perms)
    _give_new_codes_to_default_roles(new_codes)
    return {"created": created, "updated": updated, "removed": removed}


def _give_new_codes_to_default_roles(codes: list[str]) -> None:
    """A code added in a new version reaches the system roles of existing companies that have it
    by default (Admin, Manager, Agent). Only once, when the code is new: a company that later
    takes it away from a role keeps it that way."""
    from .models import Permission, Role

    if not codes:
        return
    perms = {p.code: p for p in Permission.objects.filter(code__in=codes)}
    for key, (_name, defaults) in DEFAULT_COMPANY_ROLES.items():
        wanted = [perms[c] for c in codes if c in defaults and c in perms]
        if not wanted or key == "owner":
            continue
        for role in Role.objects.filter(key=key, company__isnull=False, is_system=True):
            role.permissions.add(*wanted)


def _create_role(company, key, name, codes):
    from .models import Permission, Role

    role = Role.objects.create(company=company, key=key, name=name, is_system=True)
    role.permissions.set(Permission.objects.filter(code__in=codes))
    return role


def create_default_company_roles(company) -> dict:
    """Owner, Admin, Manager, Agent for a new company. Returns {key: Role}."""
    return {
        key: _create_role(company, key, name, codes) for key, (name, codes) in DEFAULT_COMPANY_ROLES.items()
    }


def get_or_create_root_roles() -> dict:
    from .models import Role

    roles = {}
    for key, (name, codes) in DEFAULT_ROOT_ROLES.items():
        role = Role.objects.filter(company__isnull=True, key=key).first()
        roles[key] = role or _create_role(None, key, name, codes)
    return roles


def user_permission_codes(user) -> frozenset:
    """Every permission code the user has. Inactive users have none."""
    if not user.is_authenticated or not user.is_active:
        return frozenset()
    if user.is_company_user and user.is_owner:
        return COMPANY_CODES
    role = user.role
    if role is None:
        return frozenset()
    if user.is_root_user:
        if role.company_id is not None:
            return frozenset()
        allowed = ROOT_CODES
    else:
        if role.company_id != user.company_id:
            return frozenset()  # a role of another company never counts
        allowed = COMPANY_CODES
    codes = set(role.permissions.values_list("code", flat=True))
    return frozenset(codes & allowed)


def role_rank(role) -> int:
    """Rank of a company role: system roles by key; custom roles rank like Manager (2)."""
    if role is None:
        return 0
    return COMPANY_ROLE_RANK.get(role.key, 2)


def role_codes(role) -> frozenset:
    if role is None:
        return frozenset()
    return frozenset(role.permissions.values_list("code", flat=True)) & COMPANY_CODES


def can_assign_role(actor, role) -> bool:
    """A user may give only roles of their own company, never higher than their own and never one
    with a permission they do not have themselves. Nobody can make an Owner this way (ownership
    is transferred: apps.company_admin.services.transfer_ownership)."""
    if role is None or role.company_id != actor.company_id or role.key == "owner":
        return False
    if actor.is_owner:
        return True
    if role_rank(role) > role_rank(actor.role):
        return False
    return role_codes(role) <= actor.permission_codes()


def can_edit_role(actor, role) -> bool:
    """Who may change a company role's permissions: never the Owner role, never one's own role
    (no self-promotion, no locking oneself out), never a role ranked above one's own."""
    if role is None or role.company_id != actor.company_id or role.key == "owner":
        return False
    if actor.is_owner:
        return True
    if actor.role_id == role.pk:
        return False
    return role_rank(role) <= role_rank(actor.role)
