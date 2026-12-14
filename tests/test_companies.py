from datetime import timedelta

import pytest
from django.core import mail
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.accounts.models import Invitation, User
from apps.companies.models import Company, CompanySettings, Subscription
from apps.companies.services import OwnerData, create_company, unique_slug
from apps.core.models import AuditLog
from apps.rbac.models import Role, Team
from apps.rbac.permissions import COMPANY_CODES, DEFAULT_COMPANY_ROLES

from .conftest import PASSWORD


def _create(plan, **kwargs):
    defaults = {
        "name": "Gamma Foods",
        "email": "info@gamma.test",
        "phone": "+8801711111111",
        "plan": plan,
        "owner": OwnerData(full_name="Gamma Owner", email="Owner@Gamma.test", password=PASSWORD),
    }
    defaults.update(kwargs)
    return create_company(**defaults)


def test_create_company_builds_everything(plan, root_user, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        company = _create(plan, created_by=root_user)

    assert company.slug == "gamma-foods"
    assert company.status == Company.Status.TRIAL
    assert CompanySettings.objects.get(company=company).business_hours["fri"] == []

    sub = Subscription.objects.get(company=company)
    assert sub.status == Subscription.Status.TRIAL
    assert timezone.now() + timedelta(days=13) < sub.trial_ends_at <= timezone.now() + timedelta(days=14)

    roles = {r.key: r for r in Role.objects.filter(company=company)}
    assert set(roles) == set(DEFAULT_COMPANY_ROLES)
    assert all(r.is_system for r in roles.values())
    assert set(roles["owner"].permissions.values_list("code", flat=True)) == COMPANY_CODES

    owner = User.objects.get(company=company)
    assert owner.email == "owner@gamma.test"  # stored in lower case
    assert owner.is_owner and owner.role == roles["owner"]
    assert owner.status == User.Status.ACTIVE
    assert owner.must_change_password  # root typed the password, so the owner must change it
    assert owner.check_password(PASSWORD)

    assert Team.objects.for_company(company).filter(name="Support").exists()
    log = AuditLog.objects.get(action="company.created")
    assert log.company == company and log.actor == root_user

    assert len(mail.outbox) == 1
    assert "Gamma Foods" in mail.outbox[0].subject
    assert mail.outbox[0].to == ["owner@gamma.test"]


def test_create_company_without_password_sends_invite(plan, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        company = _create(plan, owner=OwnerData(full_name="Invited Owner", email="inv@gamma.test"))
    owner = company.users.get()
    assert owner.status == User.Status.INVITED
    assert not owner.has_usable_password()
    assert Invitation.objects.filter(user=owner, accepted_at__isnull=True).count() == 1
    assert len(mail.outbox) == 1
    assert "/invite/" in mail.outbox[0].body


def test_create_company_active_status(plan):
    company = _create(plan, status=Company.Status.ACTIVE, send_welcome=False)
    assert company.subscriptions.get().status == Subscription.Status.ACTIVE


def test_duplicate_owner_email_creates_nothing(plan, company):
    owner_email = company.users.get().email
    before = Company.objects.count()
    with pytest.raises(ValidationError):
        _create(plan, owner=OwnerData(full_name="X", email=owner_email.upper(), password=PASSWORD))
    assert Company.objects.count() == before


def test_new_company_cannot_start_suspended(plan):
    with pytest.raises(ValidationError):
        _create(plan, status=Company.Status.SUSPENDED)


def test_unique_slug(plan):
    _create(plan, send_welcome=False)
    assert unique_slug("Gamma Foods") == "gamma-foods-2"
    assert unique_slug("কোম্পানি") == "company"


def test_limits_and_overrides(company):
    assert company.limit("max_users") == company.plan.max_users
    company.limit_overrides = {"max_users": 9, "features": {"campaigns": True}}
    assert company.limit("max_users") == 9
    assert company.has_feature("campaigns")
    assert not company.has_feature("api")
    with pytest.raises(ValueError):
        company.limit("nonsense")
