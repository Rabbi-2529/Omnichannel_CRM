"""Phase 2: the root panel (companies, plans, log in as, staff, roles, settings, audit log, jobs)."""

import re
from datetime import timedelta

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts import impersonation
from apps.accounts.models import Invitation, User
from apps.companies import services
from apps.companies.models import Company, Plan, Subscription
from apps.core import platform
from apps.core.models import AuditLog, PlatformSettings
from apps.rbac.models import Permission, Role
from apps.rbac.services import get_or_create_root_roles

from .conftest import PASSWORD, logged_in

pytestmark = pytest.mark.usefixtures("no_root_2fa")


@pytest.fixture
def root(root_user):
    return logged_in(root_user)


@pytest.fixture
def support_user(db):
    role = get_or_create_root_roles()["support"]
    return User.objects.create_root_user(
        "support@platform.test", "Support Person", password=PASSWORD, role=role
    )


def _create_data(plan, **extra):
    data = {
        "name": "Delta Foods",
        "email": "info@delta.test",
        "phone": "+8801711111111",
        "country": "BD",
        "timezone": "Asia/Dhaka",
        "language": "en",
        "plan": plan.pk,
        "status": "trial",
        "trial_days": 14,
        "owner_name": "Dina Owner",
        "owner_email": "dina@delta.test",
        "owner_mobile": "+8801722222222",
        "owner_access": "invite",
        "send_welcome": "on",
    }
    data.update(extra)
    return data


# --- Done when: root creates a company -> owner gets the email -> sets a password -> lands in /app/ ---
def test_done_when_company_owner_flow(root, plan, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        response = root.post(reverse("root:company_create"), _create_data(plan))
    company = Company.objects.get(name="Delta Foods")
    assert response.status_code == 302
    assert response["Location"] == reverse("root:company_detail", args=[company.public_id])
    assert company.status == Company.Status.TRIAL

    owner = company.users.get()
    assert owner.is_owner and owner.status == User.Status.INVITED
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["dina@delta.test"]
    link = re.search(r"(/invite/[^/\s\"]+/)", mail.outbox[0].body).group(1)

    visitor = Client()
    assert visitor.get(link).status_code == 200
    with django_capture_on_commit_callbacks(execute=True):
        done = visitor.post(link, {"new_password1": PASSWORD, "new_password2": PASSWORD})
    assert done.status_code == 302 and done["Location"] == "/app/"
    page = visitor.get("/app/")
    assert page.status_code == 200
    assert b"Delta Foods" in page.content
    owner.refresh_from_db()
    assert owner.status == User.Status.ACTIVE
    assert Invitation.objects.get(user=owner).accepted_at is not None


def test_create_with_password_sends_welcome_and_forces_change(root, plan, django_capture_on_commit_callbacks):
    data = _create_data(plan, owner_access="password", owner_password=PASSWORD, status="active", max_users=3)
    with django_capture_on_commit_callbacks(execute=True):
        root.post(reverse("root:company_create"), data)
    company = Company.objects.get(name="Delta Foods")
    owner = company.users.get()
    assert company.status == Company.Status.ACTIVE
    assert company.limit("max_users") == 3
    assert owner.status == User.Status.ACTIVE and owner.must_change_password
    assert owner.check_password(PASSWORD)
    assert "/login/" in mail.outbox[0].body


def test_create_without_email(root, plan, django_capture_on_commit_callbacks):
    data = _create_data(plan)
    data.pop("send_welcome")
    with django_capture_on_commit_callbacks(execute=True):
        root.post(reverse("root:company_create"), data)
    assert Company.objects.filter(name="Delta Foods").exists()
    assert mail.outbox == []


def test_create_form_errors_create_nothing(root, plan, owner):
    data = _create_data(plan, owner_email=owner.email, owner_access="password", owner_password="")
    response = root.post(reverse("root:company_create"), data)
    assert response.status_code == 200
    errors = response.context["form"].errors
    assert "owner_email" in errors and "owner_password" in errors
    assert not Company.objects.filter(name="Delta Foods").exists()


def test_disabled_plan_cannot_be_chosen(root, plan):
    Plan.objects.filter(pk=plan.pk).update(is_active=False)
    response = root.post(reverse("root:company_create"), _create_data(plan))
    assert "plan" in response.context["form"].errors


# --- List and page --------------------------------------------------------------------------------
def _dt(client, url, **params):
    """Ask a list for its DataTables rows, as the table in the page does."""
    query = {"draw": "1", "start": "0", "length": "25", **params}
    response = client.get(url, query)
    assert response.status_code == 200 and response["Content-Type"] == "application/json"
    return response.json()


def test_list_search_and_filters(root, make_company):
    make_company("Alpha Ltd")
    beta = make_company("Beta Ltd", status=Company.Status.TRIAL)
    url = reverse("root:companies")

    def names(**params):
        rows = _dt(root, url, **params)["data"]
        return {re.search(r"text-truncate\">([^<]+)</a>", row["0"]).group(1) for row in rows}

    assert names() == {"Alpha Ltd", "Beta Ltd"}
    assert names(**{"search[value]": "alpha"}) == {"Alpha Ltd"}
    assert names(**{"search[value]": beta.users.get().email}) == {"Beta Ltd"}  # owner email
    assert names(status="trial") == {"Beta Ltd"}
    assert names(plan="test") == {"Alpha Ltd", "Beta Ltd"}
    assert names(plan="none") == set()
    data = _dt(root, url, status="trial")
    assert data["recordsTotal"] == 2 and data["recordsFiltered"] == 1
    assert data["data"][0]["DT_RowAttr"]["data-href"] == reverse("root:company_detail", args=[beta.public_id])
    page = root.get(url, {"status": "trial"})
    assert page.status_code == 200 and b"data-datatable" in page.content


def test_list_sorting_and_paging(root, make_company):
    for name in ("Charlie", "Alpha", "Bravo"):
        make_company(name)
    url = reverse("root:companies")

    def names(**params):
        return [
            re.search(r"text-truncate\">([^<]+)</a>", row["0"]).group(1)
            for row in _dt(root, url, **params)["data"]
        ]

    assert names(**{"order[0][column]": "0", "order[0][dir]": "asc"}) == ["Alpha", "Bravo", "Charlie"]
    assert names(**{"order[0][column]": "0", "order[0][dir]": "desc"}) == ["Charlie", "Bravo", "Alpha"]
    assert names(**{"order[0][column]": "0", "order[0][dir]": "asc", "start": "1", "length": "1"}) == [
        "Bravo"
    ]
    # A column that does not sort, a bad number or a huge page size are ignored safely.
    assert len(names(**{"order[0][column]": "6", "length": "100000", "start": "x"})) == 3


def test_datatable_rows_are_escaped(root, make_company):
    make_company("<script>alert(1)</script>")
    row = _dt(root, reverse("root:companies"))["data"][0]
    assert "<script>" not in row["0"] and "&lt;script&gt;" in row["0"]


def test_company_page_shows_users_and_subscription(root, company, agent):
    response = root.get(reverse("root:company_detail", args=[company.public_id]))
    assert response.status_code == 200
    html = response.content.decode()
    assert agent.email in html and company.users.get(is_owner=True).email in html
    assert response.context["subscription"] == company.subscriptions.first()


def test_unknown_company_is_404(root):
    import uuid

    assert root.get(reverse("root:company_detail", args=[uuid.uuid4()])).status_code == 404


# --- Edit, plan, subscription ---------------------------------------------------------------------
def test_edit_company(root, company):
    url = reverse("root:company_edit", args=[company.public_id])
    form = root.get(url).context["form"]
    data = {k: v for k, v in form.initial.items() if v is not None and k != "logo"}
    data.update(name="Alpha Renamed", root_notes="Pays by bank")
    response = root.post(url, data)
    assert response.status_code == 302, response.context and response.context["form"].errors
    company.refresh_from_db()
    assert company.name == "Alpha Renamed" and company.root_notes == "Pays by bank"
    log = AuditLog.objects.get(action="company.updated")
    assert log.changes["name"] == ["Alpha Ltd", "Alpha Renamed"]


def test_change_plan_and_limits(root, company):
    bigger = Plan.objects.create(name="Bigger", code="bigger", max_users=50)
    url = reverse("root:company_plan", args=[company.public_id])
    response = root.post(url, {"plan": bigger.pk, "limit_max_channels": 9})
    assert response.status_code == 302
    company.refresh_from_db()
    assert company.plan == bigger
    assert company.limit("max_users") == 50 and company.limit("max_channels") == 9
    assert company.subscriptions.first().plan == bigger
    assert AuditLog.objects.filter(action="company.plan_changed").exists()


def test_paid_subscription_reopens_expired_company(root, company):
    services.set_company_status(company, Company.Status.EXPIRED)
    end = (timezone.localdate() + timedelta(days=60)).isoformat()
    url = reverse("root:company_subscription", args=[company.public_id])
    response = root.post(url, {"kind": "paid", "ends_at": end, "price": "1500", "note": "bKash 99"})
    assert response.status_code == 302
    company.refresh_from_db()
    sub = company.subscriptions.first()
    assert company.status == Company.Status.ACTIVE
    assert sub.status == Subscription.Status.ACTIVE and sub.price == 1500 and sub.note == "bKash 99"
    assert timezone.now() + timedelta(days=59) < sub.ends_at < timezone.now() + timedelta(days=61)


def test_subscription_end_must_be_future(root, company):
    url = reverse("root:company_subscription", args=[company.public_id])
    response = root.post(url, {"kind": "trial", "ends_at": "2020-01-01"})
    assert response.status_code == 200 and "ends_at" in response.context["form"].errors


def test_quick_extend_adds_days_to_current_end(root, make_company):
    company = make_company(status=Company.Status.TRIAL)
    before = company.subscriptions.first().ends_at
    root.post(reverse("root:company_subscription", args=[company.public_id]), {"extend": "30"})
    after = company.subscriptions.first()
    assert after.status == Subscription.Status.TRIAL
    assert timedelta(days=29) < after.ends_at - before < timedelta(days=31, hours=1)
    assert (
        root.post(
            reverse("root:company_subscription", args=[company.public_id]), {"extend": "999"}
        ).status_code
        == 302
    )
    assert company.subscriptions.first().ends_at == after.ends_at  # nothing changed


# --- Status ---------------------------------------------------------------------------------------
def test_suspend_activate_close_restore(root, company):
    url = reverse("root:company_status", args=[company.public_id])

    root.post(url, {"action": "suspend", "reason": "Unpaid"})
    company.refresh_from_db()
    assert company.status == Company.Status.SUSPENDED and company.suspended_reason == "Unpaid"
    assert logged_in(company.users.get(is_owner=True)).get("/app/").status_code != 200

    root.post(url, {"action": "activate"})
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE

    root.post(url, {"action": "close"})
    company.refresh_from_db()
    assert company.status == Company.Status.CLOSED and company.closed_at is not None

    root.post(url, {"action": "activate"})  # only a suspended company can be activated
    company.refresh_from_db()
    assert company.status == Company.Status.CLOSED

    root.post(url, {"action": "restore"})
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE and company.closed_at is None
    actions = set(AuditLog.objects.filter(company=company).values_list("action", flat=True))
    assert {"company.status.suspended", "company.status.closed"} <= actions


def test_status_change_only_by_post(root, company):
    assert root.get(reverse("root:company_status", args=[company.public_id])).status_code == 405


def test_resend_invite_and_reset_link(root, company, make_user, django_capture_on_commit_callbacks):
    invited = User.objects.create_company_user(
        company, "new@alpha.test", "New Person", company.users.get(is_owner=True).role
    )
    invited.status = User.Status.INVITED
    invited.save()
    active = make_user(company, "agent")
    with django_capture_on_commit_callbacks(execute=True):
        root.post(reverse("root:company_user_access", args=[company.public_id, invited.public_id]))
        root.post(reverse("root:company_user_access", args=[company.public_id, active.public_id]))
    assert [m.to for m in mail.outbox] == [[invited.email], [active.email]]
    assert "/invite/" in mail.outbox[0].body
    assert "/password/reset/" in mail.outbox[1].body
    assert AuditLog.objects.filter(action="user.invite_sent").exists()
    assert AuditLog.objects.filter(action="user.password_reset_sent").exists()


def test_user_of_another_company_is_404(root, company, other_company):
    theirs = other_company.users.get(is_owner=True)
    url = reverse("root:company_user_access", args=[company.public_id, theirs.public_id])
    assert root.post(url).status_code == 404
    url = reverse("root:company_login_as", args=[company.public_id, theirs.public_id])
    assert root.post(url).status_code == 404


# --- Root permissions -----------------------------------------------------------------------------
def test_support_role_can_look_but_not_change(support_user, company):
    client = logged_in(support_user)
    owner = company.users.get(is_owner=True)
    assert client.get(reverse("root:companies")).status_code == 200
    assert client.get(reverse("root:company_detail", args=[company.public_id])).status_code == 200
    assert client.get(reverse("root:audit_log")).status_code == 200
    for name in ("root:company_create", "root:plans", "root:staff", "root:roles", "root:settings"):
        assert client.get(reverse(name)).status_code == 403, name
    for name in ("root:company_edit", "root:company_plan", "root:company_subscription"):
        assert client.get(reverse(name, args=[company.public_id])).status_code == 403, name
    status_url = reverse("root:company_status", args=[company.public_id])
    assert client.post(status_url, {"action": "suspend"}).status_code == 403
    login_as = reverse("root:company_login_as", args=[company.public_id, owner.public_id])
    assert client.post(login_as).status_code == 403
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE


def test_detail_hides_buttons_without_permission(support_user, company):
    html = logged_in(support_user).get(reverse("root:company_detail", args=[company.public_id])).content
    assert b"login-as" not in html and b"suspend-modal" not in html and b"close-modal" not in html
    assert b"/edit/" not in html


# --- Log in as ------------------------------------------------------------------------------------
def _login_as(client, company, user):
    return client.post(reverse("root:company_login_as", args=[company.public_id, user.public_id]))


def test_login_as_and_return(root, root_user, company, owner):
    response = _login_as(root, company, owner)
    assert response.status_code == 302 and response["Location"] == reverse("app:dashboard")
    page = root.get("/app/")
    assert page.status_code == 200
    assert page.wsgi_request.user == owner
    html = page.content.decode()
    assert "impersonation-bar" in html and root_user.full_name in html
    started = AuditLog.objects.get(action="impersonation.started")
    assert started.actor == root_user and started.company == company

    # Something done while logged in as the owner is recorded with root's name too.
    data = {"full_name": "Owner Renamed", "mobile": "", "language": "en", "timezone": "Asia/Dhaka"}
    assert root.post(reverse("accounts:profile"), data).status_code == 302
    profile_log = AuditLog.objects.get(action="user.profile_updated")
    assert profile_log.actor == owner and profile_log.impersonator == root_user

    back = root.post(reverse("accounts:stop_impersonation"))
    assert back["Location"] == reverse("root:company_detail", args=[company.public_id])
    assert root.get(reverse("root:dashboard")).status_code == 200
    ended = AuditLog.objects.get(action="impersonation.ended")
    assert ended.actor == root_user


@pytest.mark.parametrize("name", ["accounts:password_change", "accounts:two_factor_setup"])
def test_root_cannot_change_security_settings_of_the_user(root, company, owner, name):
    _login_as(root, company, owner)
    response = root.get(reverse(name))
    assert response.status_code == 302 and response["Location"] == reverse("app:dashboard")


def test_logout_while_logged_in_as_returns_to_root(root, root_user, company, owner):
    _login_as(root, company, owner)
    root.post(reverse("accounts:logout"))
    assert root.get(reverse("root:dashboard")).status_code == 200


def test_cannot_log_in_as_inactive_user_or_blocked_company(root, company, owner, agent):
    agent.status = User.Status.INACTIVE
    agent.save()
    _login_as(root, company, agent)
    assert root.get(reverse("root:dashboard")).status_code == 200  # still root
    services.set_company_status(company, Company.Status.SUSPENDED)
    _login_as(root, company, owner)
    assert root.get(reverse("root:dashboard")).status_code == 200
    assert not AuditLog.objects.filter(action="impersonation.started").exists()


def test_session_ends_if_root_loses_the_permission(root, root_user, company, owner):
    _login_as(root, company, owner)
    root_user.status = User.Status.INACTIVE
    root_user.save()
    response = root.get("/app/")
    assert response.status_code == 302 and response["Location"].startswith(reverse("accounts:login"))


def test_root_2fa_device_comes_back_after_login_as(settings, root_user, company, owner):
    from django_otp import DEVICE_ID_SESSION_KEY
    from django_otp.plugins.otp_totp.models import TOTPDevice

    settings.REQUIRE_2FA_FOR_ROOT = True
    device = TOTPDevice.objects.create(user=root_user, name="phone", confirmed=True)
    client = logged_in(root_user)
    session = client.session
    session[DEVICE_ID_SESSION_KEY] = device.persistent_id
    session.save()
    assert client.get(reverse("root:dashboard")).status_code == 200

    _login_as(client, company, owner)
    assert client.get("/app/").status_code == 200
    client.post(reverse("accounts:stop_impersonation"))
    assert client.get(reverse("root:dashboard")).status_code == 200  # no new 2FA code needed


def test_impersonated_session_is_valid_for_the_socket(root, root_user, company, owner):
    _login_as(root, company, owner)
    assert root.session[impersonation.IMPERSONATOR_SESSION_KEY] == root_user.pk
    assert impersonation.valid_impersonator(root_user.pk) == root_user


# --- Plans ----------------------------------------------------------------------------------------
def _plan_data(**extra):
    data = {
        "name": "Pro",
        "code": "pro",
        "price_monthly": "2500",
        "price_yearly": "25000",
        "max_users": 20,
        "max_channels": 10,
        "max_contacts": 50000,
        "monthly_messages": 100000,
        "storage_mb": 10240,
        "sort_order": 4,
        "is_active": "on",
        "feature_list": ["website_chat", "campaigns"],
    }
    data.update(extra)
    return data


def test_plan_create_edit_toggle(root, company):
    assert root.post(reverse("root:plan_create"), _plan_data()).status_code == 302
    plan = Plan.objects.get(code="pro")
    assert plan.features == {"website_chat": True, "campaigns": True}

    edit = reverse("root:plan_edit", args=["pro"])
    root.post(edit, _plan_data(code="changed", max_users=25, feature_list=["sms"]))
    plan.refresh_from_db()
    assert plan.code == "pro" and plan.max_users == 25 and plan.features == {"sms": True}

    root.post(reverse("root:plan_toggle", args=["pro"]))
    plan.refresh_from_db()
    assert not plan.is_active
    actions = list(AuditLog.objects.filter(action__startswith="plan.").values_list("action", flat=True))
    assert sorted(actions) == ["plan.created", "plan.disabled", "plan.updated"]
    assert root.get(reverse("root:plans")).status_code == 200


def test_plan_code_is_unique(root, plan):
    response = root.post(reverse("root:plan_create"), _plan_data(code=plan.code))
    assert response.status_code == 200 and "code" in response.context["form"].errors


# --- Root staff and roles -------------------------------------------------------------------------
def test_invite_root_staff(root, root_user, django_capture_on_commit_callbacks):
    support = get_or_create_root_roles()["support"]
    data = {"full_name": "Sam Support", "email": "sam@platform.test", "mobile": "", "role": support.pk}
    with django_capture_on_commit_callbacks(execute=True):
        assert root.post(reverse("root:staff_add"), data).status_code == 302
    sam = User.objects.get(email="sam@platform.test")
    assert sam.is_root_user and sam.status == User.Status.INVITED and sam.role == support
    assert mail.outbox[0].to == ["sam@platform.test"] and "/invite/" in mail.outbox[0].body

    response = root.post(reverse("root:staff_add"), data)
    assert "email" in response.context["form"].errors  # already exists


def test_edit_root_staff_role(root, support_user):
    super_admin = get_or_create_root_roles()["super_admin"]
    url = reverse("root:staff_edit", args=[support_user.public_id])
    root.post(url, {"full_name": "Support Two", "mobile": "", "role": super_admin.pk})
    support_user.refresh_from_db()
    assert support_user.full_name == "Support Two" and support_user.role == super_admin
    assert AuditLog.objects.filter(action="root_user.role_changed").exists()


def test_last_super_admin_is_protected(root, root_user, support_user):
    support = get_or_create_root_roles()["support"]
    # Cannot deactivate yourself.
    root.post(reverse("root:staff_status", args=[root_user.public_id]), {"action": "deactivate"})
    root_user.refresh_from_db()
    assert root_user.status == User.Status.ACTIVE
    # Cannot take Super Admin from the last one.
    url = reverse("root:staff_edit", args=[root_user.public_id])
    response = root.post(url, {"full_name": root_user.full_name, "mobile": "", "role": support.pk})
    assert response.status_code == 200
    root_user.refresh_from_db()
    assert root_user.role.key == "super_admin"
    # Another person can be deactivated and activated again.
    root.post(reverse("root:staff_status", args=[support_user.public_id]), {"action": "deactivate"})
    support_user.refresh_from_db()
    assert support_user.status == User.Status.INACTIVE
    root.post(reverse("root:staff_status", args=[support_user.public_id]), {"action": "activate"})
    support_user.refresh_from_db()
    assert support_user.status == User.Status.ACTIVE


def test_company_user_is_not_root_staff(root, owner):
    assert root.get(reverse("root:staff_edit", args=[owner.public_id])).status_code == 404


def test_root_roles(root, support_user):
    codes = ["root.dashboard", "root.companies.view", "root.plans.manage"]
    perm_ids = list(Permission.objects.filter(code__in=codes).values_list("pk", flat=True))
    assert (
        root.post(reverse("root:role_create"), {"name": "Sales", "permissions": perm_ids}).status_code == 302
    )
    sales = Role.objects.get(company__isnull=True, name="Sales")
    assert set(sales.permissions.values_list("code", flat=True)) == set(codes)

    support_user.role = sales
    support_user.save()
    assert logged_in(support_user).get(reverse("root:plans")).status_code == 200

    root.post(reverse("root:role_delete", args=[sales.public_id]))
    assert Role.objects.filter(pk=sales.pk).exists()  # still has a person
    support = get_or_create_root_roles()["support"]
    root.post(reverse("root:role_delete", args=[support.public_id]))
    assert Role.objects.filter(pk=support.pk).exists()  # system role

    super_admin = get_or_create_root_roles()["super_admin"]
    assert root.get(reverse("root:role_edit", args=[super_admin.public_id])).status_code == 302

    support_user.role = support
    support_user.save()
    root.post(reverse("root:role_delete", args=[sales.public_id]))
    assert not Role.objects.filter(pk=sales.pk).exists()


def test_company_role_is_not_a_root_role(root, company):
    role = Role.objects.get(company=company, key="agent")
    assert root.get(reverse("root:role_edit", args=[role.public_id])).status_code == 404


# --- Settings -------------------------------------------------------------------------------------
def _settings_data(**extra):
    data = {
        "brand_name": "Acme Chat",
        "support_email": "help@acme.test",
        "support_phone": "",
        "smtp_host": "smtp.acme.test",
        "smtp_port": 587,
        "smtp_username": "mailer",
        "smtp_password": "smtp-secret-1",
        "smtp_security": "tls",
        "from_email": "Acme <no-reply@acme.test>",
        "sms_api_url": "",
        "sms_api_key": "",
        "sms_sender_id": "",
        "default_trial_days": 21,
        "closed_retention_days": 30,
        "grace_days": 7,
    }
    data.update(extra)
    return data


def test_settings_keep_secrets_encrypted_and_hidden(root):
    from django.db import connection

    assert root.post(reverse("root:settings"), _settings_data()).status_code == 302
    row = PlatformSettings.objects.get()
    assert row.smtp_password == "smtp-secret-1"
    with connection.cursor() as cursor:
        cursor.execute("SELECT smtp_password FROM core_platformsettings")
        assert "smtp-secret-1" not in cursor.fetchone()[0]  # stored encrypted

    page = root.get(reverse("root:settings")).content.decode()
    assert "smtp-secret-1" not in page and "Acme Chat" in page

    root.post(reverse("root:settings"), _settings_data(smtp_password=""))  # empty = keep
    assert PlatformSettings.objects.get().smtp_password == "smtp-secret-1"
    root.post(reverse("root:settings"), _settings_data(smtp_password="", clear_smtp_password="on"))
    assert PlatformSettings.objects.get().smtp_password == ""

    log = AuditLog.objects.filter(action="settings.updated").first()
    assert "smtp-secret-1" not in str(log.changes)
    assert platform.brand_name() == "Acme Chat"
    assert platform.value("default_trial_days") == 21


def test_brand_and_trial_days_are_used(root, plan, django_capture_on_commit_callbacks):
    root.post(reverse("root:settings"), _settings_data(smtp_host="", smtp_password="", default_trial_days=21))
    assert root.get(reverse("root:company_create")).context["form"]["trial_days"].initial == 21
    company = services.create_company(
        name="Echo Ltd",
        email="info@echo.test",
        phone="1",
        plan=plan,
        owner=services.OwnerData(full_name="Echo Owner", email="echo@echo.test"),
        send_welcome=False,
    )
    sub = company.subscriptions.first()
    assert timedelta(days=20) < sub.ends_at - timezone.now() <= timedelta(days=21)
    with django_capture_on_commit_callbacks(execute=True):
        root.post(reverse("root:company_create"), _create_data(plan))
    assert "Acme Chat" in mail.outbox[0].subject


def test_settings_validation(root):
    response = root.post(
        reverse("root:settings"), _settings_data(default_trial_days=0, closed_retention_days=3)
    )
    errors = response.context["form"].errors
    assert "default_trial_days" in errors and "closed_retention_days" in errors


def _image(name="logo.png", size=(64, 64), fmt="PNG"):
    import io

    from django.core.files.uploadedfile import SimpleUploadedFile
    from PIL import Image

    data = io.BytesIO()
    Image.new("RGB", size, (20, 120, 200)).save(data, fmt)
    return SimpleUploadedFile(name, data.getvalue(), content_type=f"image/{fmt.lower()}")


def test_root_sets_the_platform_logo_and_tab_icon(root, owner, settings):
    from django.core.files.storage import default_storage

    url = reverse("root:settings")
    # no logo yet: the built-in mark and icon
    login_page = Client().get(reverse("accounts:login")).content.decode()
    assert "ti-messages" in login_page and "img/logo.svg" in login_page

    response = root.post(url, _settings_data(logo=_image(), favicon=_image("icon.png", (32, 32))))
    assert response.status_code == 302
    row = PlatformSettings.objects.get()
    logo_url, icon_url = row.logo.url, row.favicon.url
    assert row.logo.name.startswith("platform/") and default_storage.exists(row.logo.name)

    login_page = Client().get(reverse("accounts:login")).content.decode()
    assert f'src="{logo_url}"' in login_page and f'rel="icon" href="{icon_url}"' in login_page
    assert "Acme Chat" in login_page  # the name is still written next to a square logo
    app_page = logged_in(owner).get(reverse("app:dashboard")).content.decode()
    assert f'src="{logo_url}"' in app_page  # the company has no logo of its own
    root_page = root.get(url).content.decode()
    assert f'src="{logo_url}"' in root_page

    # A wide logo that shows the name: the name is not written twice
    root.post(url, _settings_data(logo=_image("wide.png", (400, 80)), logo_has_name="on"))
    old_name = logo_url.removeprefix(settings.MEDIA_URL)
    row.refresh_from_db()
    assert not default_storage.exists(old_name)  # the old file is gone
    login_page = Client().get(reverse("accounts:login")).content.decode()
    assert "brand-logo-wide" in login_page and "<span>Acme Chat</span>" not in login_page
    assert row.favicon.url == icon_url  # not sent again = kept

    # Emails show the logo by its full address, and no second name next to a wide logo
    from apps.core.emails import render_email

    _subject, _text, html = render_email("test", {"full_name": "Root Person"})
    assert f'src="{settings.SITE_URL}{row.logo.url}"' in html
    assert '<span style="vertical-align:middle">Acme Chat</span>' not in html

    # Removing both brings the built-in ones back
    old_logo = row.logo.name
    root.post(url, _settings_data(remove_logo="on", remove_favicon="on"))
    row.refresh_from_db()
    assert not row.logo and not row.favicon and not default_storage.exists(old_logo)
    assert "img/logo.svg" in Client().get(reverse("accounts:login")).content.decode()
    log = AuditLog.objects.filter(action="settings.updated").first()
    assert {"logo", "favicon"} <= set(log.changes["fields"])


def test_platform_logo_must_be_a_small_real_image(root):
    from django.core.files.uploadedfile import SimpleUploadedFile

    url = reverse("root:settings")
    svg = SimpleUploadedFile(
        "logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    )
    errors = root.post(url, _settings_data(logo=svg)).context["form"].errors
    assert "logo" in errors  # not an image Pillow can read: SVG (it can carry scripts) is refused
    big = _image("big.bmp", (1600, 1600), "BMP")
    assert big.size > 2 * 1024 * 1024
    assert "logo" in root.post(url, _settings_data(logo=big)).context["form"].errors
    icon = _image("icon.bmp", (450, 450), "BMP")
    assert icon.size > 512 * 1024
    assert "favicon" in root.post(url, _settings_data(favicon=icon)).context["form"].errors
    assert not PlatformSettings.objects.filter(logo__gt="").exists()


def test_only_root_with_the_permission_changes_the_brand(support_user, owner):
    assert logged_in(support_user).get(reverse("root:settings")).status_code == 403
    assert logged_in(owner).get(reverse("root:settings")).status_code in (302, 403, 404)


def test_send_test_email(root, root_user):
    response = root.post(reverse("root:settings_test_email"))
    assert response.status_code == 302
    assert mail.outbox[0].to == [root_user.email]
    assert AuditLog.objects.filter(action="settings.test_email_sent").exists()


# --- Audit log ------------------------------------------------------------------------------------
def test_audit_log_filters(root, company, other_company):
    url = reverse("root:audit_log")
    assert root.get(url).status_code == 200
    rows = _dt(root, url)["data"]
    assert any("Company created" in row["1"] for row in rows)

    only_alpha = _dt(root, url, company=str(company.public_id))
    assert only_alpha["recordsFiltered"] >= 1
    assert all("Alpha Ltd" in row["3"] for row in only_alpha["data"])

    plans_only = _dt(root, url, group="plan.")
    assert plans_only["recordsFiltered"] == 0
    assert _dt(root, url, **{"search[value]": "Beta Ltd"})["recordsFiltered"] >= 1
    assert _dt(root, url, date_from="not a date")["recordsFiltered"] == _dt(root, url)["recordsFiltered"]
    with_changes = [row for row in rows if "DT_RowAttr" in row and row["DT_RowAttr"]]
    assert all(row["DT_RowAttr"]["data-details"].startswith("<pre") for row in with_changes)


def test_staff_list_rows(root, root_user, support_user):
    data = _dt(root, reverse("root:staff"), **{"search[value]": "support@"})
    assert data["recordsTotal"] == 2 and data["recordsFiltered"] == 1
    assert "Support Person" in data["data"][0]["0"]


# --- Scheduled jobs -------------------------------------------------------------------------------
def test_expire_due_subscriptions(make_company):
    company = make_company(status=Company.Status.TRIAL)
    sub = company.subscriptions.first()
    now = timezone.now()
    sub.ends_at = now - timedelta(days=3)
    sub.save()
    assert services.expire_due_subscriptions(now) == []  # still in the 7 grace days
    sub.ends_at = now - timedelta(days=8)
    sub.save()
    assert services.expire_due_subscriptions(now) == [company]
    company.refresh_from_db()
    assert company.status == Company.Status.EXPIRED
    assert company.subscriptions.first().status == Subscription.Status.EXPIRED


def test_purge_closed_companies(make_company):
    keep = make_company("Keep Ltd")
    gone = make_company("Gone Ltd")
    gone_owner_email = gone.users.get().email
    services.set_company_status(keep, Company.Status.CLOSED)
    services.set_company_status(gone, Company.Status.CLOSED)
    Company.objects.filter(pk=gone.pk).update(closed_at=timezone.now() - timedelta(days=31))
    assert services.purge_closed_companies() == ["Gone Ltd"]
    assert Company.objects.filter(pk=keep.pk).exists()
    assert not Company.objects.filter(pk=gone.pk).exists()
    assert not User.objects.filter(email=gone_owner_email).exists()
    log = AuditLog.objects.get(action="company.purged")
    assert log.changes["name"] == "Gone Ltd"


def test_purge_removes_a_company_with_campaigns_and_deals(make_company):
    """Campaign -> channel and deal -> stage block deleting the channel or stage alone, but not
    the whole company (found by the Phase 12 load test reset)."""
    from apps.campaigns.models import Campaign
    from apps.channels.models import ChannelAccount
    from apps.sales import services as sales

    gone = make_company("Busy Ltd")
    owner = gone.users.get()
    sms = ChannelAccount.objects.create(company=gone, type="sms", name="Promo", credentials={}, settings={})
    Campaign.objects.create(company=gone, channel_account=sms, name="Eid", body="Hi", created_by=owner)
    sales.create_deal(gone, data={"title": "Big order"}, by=owner)
    services.set_company_status(gone, Company.Status.CLOSED)
    Company.objects.filter(pk=gone.pk).update(closed_at=timezone.now() - timedelta(days=31))
    assert services.purge_closed_companies() == ["Busy Ltd"]
    assert not Company.objects.filter(pk=gone.pk).exists()
    assert not Campaign.objects.filter(company_id=gone.pk).exists()


# --- Real time ------------------------------------------------------------------------------------
def test_company_changes_are_pushed_to_root(monkeypatch, root, company):
    sent = []
    monkeypatch.setattr(services, "push_to_root", lambda kind, data: sent.append((kind, data)))
    monkeypatch.setattr(services, "push_to_company", lambda *args, **kwargs: None)
    root.post(reverse("root:company_status", args=[company.public_id]), {"action": "suspend"})
    assert [data["id"] for kind, data in sent if kind == "root.companies.changed"] == [str(company.public_id)]


def test_live_refresh_does_not_use_up_messages(root, company):
    response = root.post(reverse("root:company_status", args=[company.public_id]), {"action": "suspend"})
    assert response.status_code == 302
    detail = reverse("root:company_detail", args=[company.public_id])
    refresh = root.get(detail, headers={"X-Live-Refresh": "1"})
    assert b"The company is suspended" not in refresh.content
    assert b"The company is suspended" in root.get(detail).content
