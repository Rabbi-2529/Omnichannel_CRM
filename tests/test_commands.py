from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from apps.accounts.models import User
from apps.companies.models import Company


def test_create_root_user(db):
    call_command(
        "create_root_user",
        email="Boss@Platform.test",
        name="Boss",
        password="V3ry-Strong-Pass",
        stdout=StringIO(),
    )
    user = User.objects.get(email="boss@platform.test")
    assert user.is_root_user and user.company is None
    assert user.role.key == "super_admin" and not user.is_staff


def test_create_root_user_rejects_weak_password(db):
    with pytest.raises(CommandError):
        call_command("create_root_user", email="a@b.test", name="A", password="123", stdout=StringIO())


def test_seed_demo(settings, db):
    settings.DEBUG = True
    settings.DEMO_PASSWORD = "Demo-Pass-123"
    call_command("seed_demo", stdout=StringIO())
    call_command("seed_demo", stdout=StringIO())  # second run changes nothing
    company = Company.objects.get(slug="demo")
    assert company.users.count() == 4
    assert User.objects.filter(level=User.Level.ROOT, email="root@demo.test").count() == 1
    owner = company.users.get(is_owner=True)
    assert owner.check_password("Demo-Pass-123") and not owner.must_change_password


def test_seed_demo_refuses_in_production(settings, db):
    settings.DEBUG = False
    with pytest.raises(CommandError):
        call_command("seed_demo", stdout=StringIO())


def test_sync_permissions_command(db):
    out = StringIO()
    call_command("sync_permissions", stdout=out)
    assert "Permissions:" in out.getvalue()
