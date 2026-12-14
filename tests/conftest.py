import pytest
from django.test import Client

from apps.accounts.models import User
from apps.companies.models import Company, Plan
from apps.companies.services import OwnerData, create_company
from apps.core import platform
from apps.core.presence import get_presence
from apps.rbac.models import Role
from apps.rbac.services import get_or_create_root_roles

PASSWORD = "Str0ng-Test-Pass!"  # test value only
BACKEND = "apps.accounts.backends.EmailBackend"


@pytest.fixture(autouse=True)
def _fresh_presence():
    get_presence.cache_clear()
    yield
    get_presence.cache_clear()


@pytest.fixture(autouse=True)
def _fresh_cache():
    """Rate-limit counters and other cached values start empty in every test (all test clients
    call from the same address, so counts must not carry over)."""
    from django.core.cache import cache

    cache.clear()
    yield


@pytest.fixture(autouse=True)
def _fresh_platform_settings():
    """The settings are cached; a test that saves them must not leak into the next one."""
    platform.clear_cache()
    yield
    platform.clear_cache()


@pytest.fixture(autouse=True)
def _default_language_and_timezone():
    """A request switches the thread's language and timezone and nothing switches them back, so
    a test that called a view as a Bangla user would leave Bangla on for the next test."""
    from django.utils import timezone, translation

    yield
    translation.deactivate()
    timezone.deactivate()


@pytest.fixture
def plan(db):
    return Plan.objects.create(name="Test plan", code="test", max_users=5)


@pytest.fixture
def make_company(db, plan):
    count = {"n": 0}

    def _make(name=None, status=Company.Status.ACTIVE, owner_password=PASSWORD, **kwargs):
        count["n"] += 1
        n = count["n"]
        company = create_company(
            name=name or f"Company {n}",
            email=f"info{n}@co.test",
            phone="+8801700000000",
            plan=plan,
            status=status,
            owner=OwnerData(full_name=f"Owner {n}", email=f"owner{n}@co.test", password=owner_password),
            send_welcome=False,
            **kwargs,
        )
        User.objects.filter(company=company, is_owner=True).update(must_change_password=False)
        return company

    return _make


@pytest.fixture
def company(make_company):
    return make_company("Alpha Ltd")


@pytest.fixture
def other_company(make_company):
    return make_company("Beta Ltd")


@pytest.fixture
def owner(company):
    return company.users.get(is_owner=True)


@pytest.fixture
def make_user(db):
    def _make(company, role_key="agent", email=None, **kwargs):
        role = Role.objects.get(company=company, key=role_key)
        email = email or f"{role_key}{User.objects.count()}@{company.slug}.test"
        return User.objects.create_company_user(
            company, email, f"{role_key.title()} Person", role, password=PASSWORD, **kwargs
        )

    return _make


@pytest.fixture
def agent(company, make_user):
    return make_user(company, "agent")


@pytest.fixture
def root_user(db):
    role = get_or_create_root_roles()["super_admin"]
    return User.objects.create_root_user("root@platform.test", "Root Person", password=PASSWORD, role=role)


@pytest.fixture
def no_root_2fa(settings):
    settings.REQUIRE_2FA_FOR_ROOT = False


def logged_in(user) -> Client:
    client = Client()
    client.force_login(user, backend=BACKEND)
    return client
