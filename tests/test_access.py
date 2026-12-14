from django.test import Client
from django.urls import reverse

from apps.rbac.models import Role

from .conftest import logged_in


def test_anonymous_goes_to_login(db):
    client = Client()
    assert client.get("/")["Location"] == "/login/"
    assert client.get("/app/")["Location"].startswith("/login/?next=/app/")
    assert client.get("/root/")["Location"].startswith("/login/?next=/root/")


def test_home_sends_each_level_to_its_panel(owner, root_user, no_root_2fa):
    assert logged_in(owner).get("/")["Location"] == "/app/"
    assert logged_in(root_user).get("/")["Location"] == "/root/"


def test_company_user_cannot_open_root_panel(owner):
    assert logged_in(owner).get("/root/").status_code == 403


def test_root_user_is_sent_to_root_panel(root_user, no_root_2fa):
    client = logged_in(root_user)
    assert client.get("/app/")["Location"] == reverse("root:dashboard")
    assert client.get("/root/").status_code == 200


def test_dashboards_render(owner, agent, root_user, no_root_2fa):
    page = logged_in(owner).get("/app/")
    assert page.status_code == 200
    assert b"crm-realtime" in page.content  # real-time client is on the page
    assert logged_in(agent).get("/app/").status_code == 200
    assert logged_in(root_user).get("/root/").status_code == 200
    assert logged_in(owner).get(reverse("accounts:profile")).status_code == 200


def test_permission_is_checked(company, make_user):
    empty_role = Role.objects.create(company=company, name="No rights")
    user = make_user(company, "agent")
    user.role = empty_role
    user.save()
    assert logged_in(user).get("/app/").status_code == 403


def test_health(db):
    response = Client().get("/health/")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "cache": "ok", "workers": "unknown"}


def test_404_page(owner):
    response = logged_in(owner).get("/no-such-page/")
    assert response.status_code == 404


def test_language_switch_for_visitors(db):
    client = Client()
    response = client.post(reverse("accounts:set_language"), {"language": "bn", "next": "/login/"})
    assert response["Location"] == "/login/"
    assert client.get("/login/").headers["Content-Language"] == "bn"


def test_bangla_translations_are_loaded(db):
    client = Client()
    client.post(reverse("accounts:set_language"), {"language": "bn", "next": "/login/"})
    page = client.get("/login/").content.decode()
    assert "আপনার অ্যাকাউন্টে লগইন করুন" in page  # "Log in to your account"
