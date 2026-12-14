from django.test import RequestFactory

from apps.accounts.models import User
from apps.core.menus import build_menu
from apps.rbac.models import Permission, Role
from apps.rbac.permissions import ALL_PERMISSIONS, COMPANY_CODES, ROOT_CODES
from apps.rbac.services import can_assign_role, sync_permissions


def test_sync_is_idempotent(db):
    sync_permissions()
    result = sync_permissions()
    assert result == {"created": 0, "updated": 0, "removed": 0}
    assert Permission.objects.count() == len(ALL_PERMISSIONS)


def test_sync_removes_unknown_codes(db):
    Permission.objects.create(code="old.thing", label="Old", group="Old", level="company")
    assert sync_permissions()["removed"] == 1
    assert not Permission.objects.filter(code="old.thing").exists()


def test_default_role_matrix(company, owner, make_user):
    admin = make_user(company, "admin")
    manager = make_user(company, "manager")
    agent = make_user(company, "agent")

    assert owner.permission_codes() == COMPANY_CODES
    assert admin.can("settings.users") and not admin.can("settings.billing")
    assert not admin.can("company.transfer_ownership")
    assert manager.can("contacts.export") and manager.can("inbox.view_all")
    assert not manager.can("settings.users") and not manager.can("automation.manage")
    assert agent.can("inbox.reply") and agent.can("dashboard.view")
    assert not agent.can("inbox.view_all") and not agent.can("contacts.export")
    assert not agent.can("root.dashboard")


def test_root_permissions(root_user):
    assert root_user.permission_codes() == ROOT_CODES
    assert not root_user.can("contacts.view")


def test_role_of_other_company_gives_nothing(company, other_company, make_user):
    user = make_user(company, "agent")
    user.role = Role.objects.get(company=other_company, key="admin")
    assert user.permission_codes() == frozenset()


def test_inactive_user_has_no_permissions(owner):
    owner.status = User.Status.INACTIVE
    assert owner.permission_codes() == frozenset()


def test_no_role_escalation(company, other_company, owner, make_user):
    admin = make_user(company, "admin")
    manager = make_user(company, "manager")
    roles = {r.key: r for r in Role.objects.filter(company=company)}
    assert can_assign_role(owner, roles["admin"])
    assert not can_assign_role(owner, roles["owner"])  # ownership is transferred, never given
    assert can_assign_role(admin, roles["manager"]) and can_assign_role(admin, roles["admin"])
    assert not can_assign_role(manager, roles["admin"])
    assert not can_assign_role(admin, Role.objects.get(company=other_company, key="agent"))


def _menu(user, path="/"):
    request = RequestFactory().get(path)
    request.user = user
    return build_menu(request)


def test_menu_shows_only_built_and_allowed_items(agent, root_user):
    labels = [str(item["label"]) for item in _menu(agent, "/app/")]
    # Deals, tickets and the rest arrive in later phases; Settings is not for agents.
    assert labels == ["Dashboard", "Inbox", "Contacts", "Accounts", "Tasks", "Reports"]
    assert _menu(agent, "/app/")[0]["active"]
    root_labels = [str(i["label"]) for i in _menu(root_user)]
    root_built = [
        "Dashboard",
        "Companies",
        "Plans",
        "Billing",
        "Reports",
        "Root staff",
        "Settings",
        "Audit log",
        "System",
        "Fix list",
        "Pilot",
    ]
    assert root_labels == root_built


def test_root_menu_follows_root_permissions(db):
    from apps.rbac.services import get_or_create_root_roles

    support = User.objects.create_root_user(
        "support@platform.test", "Support", role=get_or_create_root_roles()["support"]
    )
    assert [str(i["label"]) for i in _menu(support)] == ["Dashboard", "Companies", "Audit log"]


def test_menu_hides_items_without_permission(company, agent):
    agent.role.permissions.remove(*Permission.objects.filter(code__in=["dashboard.view", "contacts.view"]))
    agent = User.objects.get(pk=agent.pk)
    assert [str(item["label"]) for item in _menu(agent)] == ["Inbox", "Tasks", "Reports"]


def test_system_role_names_follow_the_language(company):
    from django.utils import translation

    agent_role = Role.objects.get(company=company, key="agent")
    with translation.override("bn"):
        assert agent_role.display_name == "এজেন্ট"
        agent_role.name = "Support desk"  # renamed by the company: shown as typed
        assert agent_role.display_name == "Support desk"
    assert Role.objects.get(company=company, key="agent").display_name == "Agent"
