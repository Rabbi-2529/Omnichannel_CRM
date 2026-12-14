"""Phase 3: company settings, users, roles and teams.

Done when: the owner creates a manager and an agent; the agent sees only allowed menus and pages
(tested per role); an extra user beyond the plan limit is refused.
"""

import pytest
from django.core import mail
from django.urls import reverse

from apps.accounts.models import User
from apps.core.models import AuditLog
from apps.crm.models import Contact, Task
from apps.rbac.models import Permission, Role, Team

from .conftest import PASSWORD, logged_in


def _role(company, key):
    return Role.objects.get(company=company, key=key)


def _add_user(client, company, *, email, role_key, access="invite", **extra):
    data = {
        "full_name": extra.pop("full_name", email.split("@")[0].title()),
        "email": email,
        "role": _role(company, role_key).pk,
        "access": access,
        "max_open_chats": 10,
        **extra,
    }
    return client.post(reverse("app:settings_user_add"), data)


# --- Done when ------------------------------------------------------------------------------------
def test_owner_creates_a_manager_and_an_agent(company, owner, django_capture_on_commit_callbacks):
    client = logged_in(owner)
    with django_capture_on_commit_callbacks(execute=True):  # the emails go out after the commit
        response = _add_user(client, company, email="manager@alpha.test", role_key="manager")
        assert response.status_code == 302
        response = _add_user(
            client, company, email="agent@alpha.test", role_key="agent", access="password", password=PASSWORD
        )
        assert response.status_code == 302

    manager = User.objects.get(email="manager@alpha.test")
    agent = User.objects.get(email="agent@alpha.test")
    assert manager.company == company and manager.role.key == "manager"
    assert manager.status == User.Status.INVITED  # invite link: no password until they choose one
    assert agent.role.key == "agent" and agent.status == User.Status.ACTIVE
    assert agent.check_password(PASSWORD) and agent.must_change_password
    assert [m.to for m in mail.outbox] == [["manager@alpha.test"], ["agent@alpha.test"]]
    assert AuditLog.objects.filter(action="user.created", company=company).count() == 2


def test_user_beyond_the_plan_limit_is_refused(company, owner, make_user):
    for _ in range(company.limit("max_users") - 1):  # the owner already takes one seat
        make_user(company, "agent")
    response = _add_user(logged_in(owner), company, email="one-too-many@alpha.test", role_key="agent")
    assert response.status_code == 200  # the form again, with the reason
    assert "allows" in response.content.decode()
    assert not User.objects.filter(email="one-too-many@alpha.test").exists()


def test_reactivating_a_user_beyond_the_plan_limit_is_refused(company, owner, make_user):
    sleeper = make_user(company, "agent", status=User.Status.INACTIVE)
    for _ in range(company.limit("max_users") - 1):
        make_user(company, "agent")
    logged_in(owner).post(
        reverse("app:settings_user_status", args=[sleeper.public_id]), {"action": "activate"}
    )
    sleeper.refresh_from_db()
    assert sleeper.status == User.Status.INACTIVE


AGENT_MENU = {"Dashboard", "Contacts", "Accounts", "Tasks"}
MANAGER_MENU = AGENT_MENU | {"Settings"}


def _menu_labels(client):
    response = client.get(reverse("app:dashboard"))
    assert response.status_code == 200
    return {str(item["label"]) for item in response.context["menu"]}


@pytest.mark.parametrize(
    ("role_key", "expected_menu"),
    [("agent", AGENT_MENU), ("manager", MANAGER_MENU)],
)
def test_menus_follow_the_role(company, make_user, role_key, expected_menu):
    labels = _menu_labels(logged_in(make_user(company, role_key)))
    # Menus of later phases (inbox, deals, ...) may also show; what matters is what must and must not.
    assert expected_menu <= labels
    if role_key == "agent":
        assert "Settings" not in labels


PAGES = [
    # (url name, agent, manager, admin)
    ("app:settings_company", 403, 403, 200),
    ("app:settings_hours", 403, 403, 200),
    ("app:settings_users", 403, 403, 200),
    ("app:settings_user_add", 403, 403, 200),
    ("app:settings_roles", 403, 403, 200),
    ("app:settings_teams", 403, 403, 200),
    ("app:settings_tags", 403, 200, 200),
    ("app:settings_fields", 403, 200, 200),
    ("app:contacts", 200, 200, 200),
    ("app:contact_create", 200, 200, 200),
    ("app:contacts_export", 403, 200, 200),
    ("app:contact_imports", 403, 200, 200),
    ("app:contacts_duplicates", 403, 200, 200),
    ("app:accounts", 200, 200, 200),
    ("app:tasks", 200, 200, 200),
]


@pytest.mark.parametrize(("name", "agent_code", "manager_code", "admin_code"), PAGES)
def test_pages_follow_the_role(company, make_user, name, agent_code, manager_code, admin_code):
    for role_key, expected in (("agent", agent_code), ("manager", manager_code), ("admin", admin_code)):
        response = logged_in(make_user(company, role_key)).get(reverse(name))
        assert response.status_code == expected, (name, role_key, response.status_code)


def test_settings_home_opens_the_first_allowed_section(company, make_user):
    assert logged_in(make_user(company, "admin")).get(reverse("app:settings"))["Location"] == reverse(
        "app:settings_company"
    )
    assert logged_in(make_user(company, "manager")).get(reverse("app:settings"))["Location"] == reverse(
        "app:settings_tags"
    )
    assert logged_in(make_user(company, "agent")).get(reverse("app:settings")).status_code == 403


# --- Roles ---------------------------------------------------------------------------------------
def test_custom_role_with_the_permission_grid(company, owner, make_user):
    codes = ["dashboard.view", "contacts.view", "tasks.manage"]
    perms = Permission.objects.filter(code__in=codes)
    response = logged_in(owner).post(
        reverse("app:settings_role_create"), {"name": "Field sales", "permissions": [p.code for p in perms]}
    )
    assert response.status_code == 302
    role = Role.objects.get(company=company, name="Field sales")
    assert set(role.permissions.values_list("code", flat=True)) == set(codes)

    person = User.objects.create_company_user(
        company, "sales@alpha.test", "Sales Person", role, password=PASSWORD
    )
    client = logged_in(person)
    assert client.get(reverse("app:contacts")).status_code == 200
    assert client.get(reverse("app:contact_create")).status_code == 403  # no contacts.create
    assert client.get(reverse("app:settings")).status_code == 403


def test_admin_cannot_grant_a_permission_they_do_not_have(company, make_user):
    admin = make_user(company, "admin")
    response = logged_in(admin).post(
        reverse("app:settings_role_create"),
        {"name": "Sneaky", "permissions": ["contacts.view", "settings.billing"]},
    )
    assert response.status_code == 200
    assert not Role.objects.filter(company=company, name="Sneaky").exists()


def test_admin_cannot_give_the_owner_role_or_change_their_own_role(company, make_user):
    admin = make_user(company, "admin")
    client = logged_in(admin)
    response = _add_user(client, company, email="boss@alpha.test", role_key="owner")
    assert response.status_code == 200
    assert not User.objects.filter(email="boss@alpha.test").exists()
    for role in (admin.role, _role(company, "owner")):
        before = set(role.permissions.values_list("code", flat=True))
        client.post(
            reverse("app:settings_role_edit", args=[role.public_id]),
            {"name": "Changed", "permissions": ["contacts.view"]},
        )
        role.refresh_from_db()
        assert set(role.permissions.values_list("code", flat=True)) == before
        assert role.name != "Changed"


def test_system_role_cannot_be_deleted_and_used_role_is_kept(company, owner, make_user):
    client = logged_in(owner)
    client.post(reverse("app:settings_role_delete", args=[_role(company, "agent").public_id]))
    assert Role.objects.filter(company=company, key="agent").exists()

    custom = Role.objects.create(company=company, name="Temp")
    User.objects.create_company_user(company, "temp@alpha.test", "Temp Person", custom, password=PASSWORD)
    client.post(reverse("app:settings_role_delete", args=[custom.public_id]))
    assert Role.objects.filter(pk=custom.pk).exists()


def test_role_change_is_audited(company, owner, make_user):
    agent = make_user(company, "agent")
    response = logged_in(owner).post(
        reverse("app:settings_user_edit", args=[agent.public_id]),
        {
            "full_name": agent.full_name,
            "email": agent.email,
            "role": _role(company, "manager").pk,
            "max_open_chats": 5,
        },
    )
    assert response.status_code == 302
    agent.refresh_from_db()
    assert agent.role.key == "manager"
    entry = AuditLog.objects.filter(action="user.updated", company=company).latest("created_at")
    assert "role" in entry.changes


# --- Teams ---------------------------------------------------------------------------------------
def test_team_lead_is_always_a_member(company, owner, make_user):
    lead, member = make_user(company, "manager"), make_user(company, "agent")
    response = logged_in(owner).post(
        reverse("app:settings_team_create"), {"name": "Sales", "lead": lead.pk, "members": [member.pk]}
    )
    assert response.status_code == 302
    team = Team.objects.get(company=company, name="Sales")
    assert set(team.members.all()) == {lead, member}


# --- Deactivate, hand over, transfer ownership -----------------------------------------------------
def test_deactivating_a_user_hands_over_their_work(company, owner, make_user):
    leaving, taker = make_user(company, "agent"), make_user(company, "manager")
    contact = Contact.objects.create(company=company, full_name="Their customer", owner=leaving)
    open_task = Task.objects.create(company=company, title="Call back", assigned_to=leaving)
    done_task = Task.objects.create(
        company=company, title="Old", assigned_to=leaving, status=Task.Status.DONE
    )

    response = logged_in(owner).post(
        reverse("app:settings_user_status", args=[leaving.public_id]),
        {"action": "deactivate", "reassign_to": taker.pk},
    )
    assert response.status_code == 302
    leaving.refresh_from_db()
    contact.refresh_from_db()
    open_task.refresh_from_db()
    done_task.refresh_from_db()
    assert leaving.status == User.Status.INACTIVE
    assert contact.owner == taker and open_task.assigned_to == taker
    assert done_task.assigned_to == leaving  # finished work keeps its history
    assert AuditLog.objects.filter(action="user.work_reassigned", company=company).exists()


def test_nobody_can_deactivate_the_owner_or_themselves(company, owner, make_user):
    admin = make_user(company, "admin")
    logged_in(admin).post(
        reverse("app:settings_user_status", args=[owner.public_id]), {"action": "deactivate"}
    )
    logged_in(admin).post(
        reverse("app:settings_user_status", args=[admin.public_id]), {"action": "deactivate"}
    )
    owner.refresh_from_db()
    admin.refresh_from_db()
    assert owner.status == User.Status.ACTIVE and admin.status == User.Status.ACTIVE


def test_owner_transfers_ownership(company, owner, make_user):
    successor = make_user(company, "admin")
    response = logged_in(owner).post(
        reverse("app:settings_transfer"), {"new_owner": successor.pk, "password": PASSWORD}
    )
    assert response.status_code == 302
    owner.refresh_from_db()
    successor.refresh_from_db()
    assert successor.is_owner and successor.role.key == "owner"
    assert not owner.is_owner and owner.role.key == "admin"


# --- Company profile and hours ---------------------------------------------------------------------
def test_business_hours_and_holidays_are_saved(company, owner):
    data = {"holiday_date": ["2026-12-16"], "holiday_name": ["Victory Day"]}
    for day in ("mon", "tue", "wed", "thu", "sun"):
        data |= {f"{day}_open": "on", f"{day}_from": "09:00", f"{day}_to": "18:00"}
    response = logged_in(owner).post(reverse("app:settings_hours"), data)
    assert response.status_code == 302
    settings = company.settings
    settings.refresh_from_db()
    assert settings.business_hours["mon"] == [["09:00", "18:00"]]
    assert settings.business_hours["fri"] == []  # closed
    assert settings.holidays == [{"date": "2026-12-16", "name": "Victory Day"}]


# --- My profile: notification choices --------------------------------------------------------------
def test_notification_choices_are_saved(company, make_user):
    agent = make_user(company, "agent")
    response = logged_in(agent).post(reverse("accounts:notification_prefs"), {"desktop": "on"})
    assert response.status_code == 302
    agent.refresh_from_db()
    assert agent.wants("desktop") and not agent.wants("sound")
    assert not agent.wants("email_task_assigned")
