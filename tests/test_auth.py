import re

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse
from django_otp.oath import totp
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.models import LoginLog, User
from apps.accounts.services import create_invitation, deactivate_user
from apps.companies.models import Company
from apps.companies.services import set_company_status

from .conftest import PASSWORD, logged_in

LOGIN = "/login/"


def _post_login(client, email, password=PASSWORD, **extra):
    return client.post(LOGIN, {"email": email, "password": password, **extra})


def _code(device):
    return str(totp(device.bin_key, device.step, device.t0, device.digits, device.drift)).zfill(device.digits)


def test_company_user_logs_in_to_app(owner):
    client = Client()
    response = _post_login(client, owner.email.upper())  # email is not case sensitive
    assert response.status_code == 302 and response["Location"] == "/app/"
    assert client.get("/app/").status_code == 200
    assert LoginLog.objects.filter(user=owner, event=LoginLog.Event.LOGIN).exists()


def test_safe_next_only(owner):
    response = _post_login(Client(), owner.email, next="https://evil.example/")
    assert response["Location"] == "/app/"
    response = _post_login(Client(), owner.email, next="/account/profile/")
    assert response["Location"] == "/account/profile/"


def test_wrong_password(owner):
    response = _post_login(Client(), owner.email, "wrong-password")
    assert response.status_code == 200
    assert "not correct" in response.content.decode()
    assert LoginLog.objects.filter(email=owner.email, event=LoginLog.Event.FAILED).exists()


def test_suspended_company_cannot_log_in(company, owner):
    company.status = Company.Status.SUSPENDED
    company.save()
    response = _post_login(Client(), owner.email)
    assert response.status_code == 200
    assert "suspended" in response.content.decode()
    assert LoginLog.objects.filter(user=owner, event=LoginLog.Event.BLOCKED, reason="suspended").exists()


@pytest.mark.parametrize("status", [User.Status.INACTIVE, User.Status.INVITED])
def test_inactive_or_invited_user_cannot_log_in(owner, status):
    owner.status = status
    owner.save()
    response = _post_login(Client(), owner.email)
    assert response.status_code == 200
    assert "_auth_user_id" not in response.client.session


def test_lockout_after_five_wrong_passwords(owner):
    client = Client()
    for _ in range(5):
        _post_login(client, owner.email, "wrong-password")
    response = _post_login(client, owner.email)  # even the right password is refused now
    assert response.status_code in (403, 429)
    assert "_auth_user_id" not in client.session


def test_forced_password_change(owner):
    owner.must_change_password = True
    owner.save()
    client = logged_in(owner)
    assert client.get("/app/")["Location"] == reverse("accounts:password_change")
    response = client.post(
        reverse("accounts:password_change"),
        {
            "old_password": PASSWORD,
            "new_password1": "An0ther-Good-Pass",
            "new_password2": "An0ther-Good-Pass",
        },
    )
    assert response.status_code == 302
    owner.refresh_from_db()
    assert not owner.must_change_password
    assert client.get("/app/").status_code == 200  # still logged in after the change


def test_root_must_set_up_two_factor(root_user):
    client = logged_in(root_user)
    assert client.get("/root/")["Location"] == reverse("accounts:two_factor_setup")
    page = client.get(reverse("accounts:two_factor_setup"))
    assert page.status_code == 200 and b"<svg" in page.content

    device = TOTPDevice.objects.get(user=root_user, confirmed=False)
    response = client.post(reverse("accounts:two_factor_setup"), {"token": _code(device)})
    assert response.status_code == 302
    device.refresh_from_db()
    assert device.confirmed
    assert client.get("/root/").status_code == 200


def test_two_factor_login(owner):
    device = TOTPDevice.objects.create(user=owner, name="phone", confirmed=True)
    client = Client()
    response = _post_login(client, owner.email)
    assert response["Location"] == reverse("accounts:two_factor_verify")
    assert "_auth_user_id" not in client.session  # not logged in before the code

    bad = client.post(reverse("accounts:two_factor_verify"), {"token": "000000"})
    assert bad.status_code == 200
    assert LoginLog.objects.filter(user=owner, event=LoginLog.Event.OTP_FAILED).exists()

    device.refresh_from_db()
    assert device.throttling_failure_count == 1  # django-otp slows down guessing
    device.throttle_reset()
    good = client.post(reverse("accounts:two_factor_verify"), {"token": _code(device)})
    assert good["Location"] == "/app/"
    assert client.get("/app/").status_code == 200


def test_session_without_two_factor_step_is_dropped(owner):
    client = logged_in(owner)  # logged in before a device existed
    TOTPDevice.objects.create(user=owner, name="phone", confirmed=True)
    response = client.get("/app/")
    assert response["Location"] == reverse("accounts:login")


def test_invite_flow(company, make_user):
    invited = make_user(company, "agent", status=User.Status.INVITED)
    _invitation, token = create_invitation(invited)
    url = reverse("accounts:invite_accept", args=[token])
    client = Client()
    assert client.get(url).status_code == 200

    response = client.post(url, {"new_password1": "Welc0me-Agent-1", "new_password2": "Welc0me-Agent-1"})
    assert response["Location"] == "/app/"
    invited.refresh_from_db()
    assert invited.status == User.Status.ACTIVE
    assert Client().get(url).status_code == 410  # used once only


def test_new_invite_cancels_old_link(company, make_user):
    invited = make_user(company, "agent", status=User.Status.INVITED)
    _old, old_token = create_invitation(invited)
    create_invitation(invited)
    assert Client().get(reverse("accounts:invite_accept", args=[old_token])).status_code == 410


def test_password_reset(owner, django_capture_on_commit_callbacks):
    client = Client()
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("accounts:password_reset"), {"email": owner.email})
    assert response["Location"] == reverse("accounts:password_reset_done")
    assert len(mail.outbox) == 1
    link = re.search(r"http://testserver(/password/reset/\S+/)", mail.outbox[0].body).group(1)

    page = client.get(link, follow=True)
    assert page.status_code == 200 and page.context["validlink"]
    response = client.post(
        page.redirect_chain[-1][0], {"new_password1": "Res3t-Pass-Ok", "new_password2": "Res3t-Pass-Ok"}
    )
    assert response["Location"] == reverse("accounts:password_reset_complete")
    owner.refresh_from_db()
    assert owner.check_password("Res3t-Pass-Ok")


def test_password_reset_unknown_email_sends_nothing(db, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        response = Client().post(reverse("accounts:password_reset"), {"email": "nobody@nowhere.test"})
    assert response.status_code == 302
    assert mail.outbox == []


def test_logout_needs_post(owner):
    client = logged_in(owner)
    assert client.get(reverse("accounts:logout")).status_code == 405
    client.post(reverse("accounts:logout"))
    assert client.get("/app/").status_code == 302


def test_deactivated_user_is_logged_out_at_once(owner, agent):
    client = logged_in(agent)
    assert client.get("/app/").status_code == 200
    deactivate_user(agent, by=owner)
    assert client.get("/app/")["Location"].startswith(reverse("accounts:login"))


def test_suspended_company_logs_users_out(company, agent):
    client = logged_in(agent)
    set_company_status(company, Company.Status.SUSPENDED, reason="unpaid")
    response = client.get("/app/")
    assert response["Location"] == reverse("accounts:login")
    assert "_auth_user_id" not in client.session


def test_expired_company(company, owner, agent):
    company.status = Company.Status.EXPIRED
    company.save()
    owner_client = logged_in(owner)
    assert owner_client.get("/app/")["Location"] == reverse("app:settings_billing")  # pay to come back
    assert owner_client.get(reverse("app:subscription_expired"))["Location"] == reverse(
        "app:settings_billing"
    )
    assert owner_client.get(reverse("app:settings_billing")).status_code == 200
    assert "expired" in _post_login(Client(), agent.email).content.decode()


def test_log_out_other_devices(owner):
    phone, laptop = logged_in(owner), logged_in(owner)
    response = laptop.post(reverse("accounts:logout_other_devices"))
    assert response.status_code == 302
    assert laptop.get("/app/").status_code == 200
    assert phone.get("/app/").status_code == 302


def test_profile_update(owner):
    client = logged_in(owner)
    response = client.post(
        reverse("accounts:profile"),
        {"full_name": "New Name", "mobile": "017", "language": "bn", "timezone": ""},
    )
    assert response.status_code == 302
    owner.refresh_from_db()
    assert owner.full_name == "New Name" and owner.language == "bn"
    page = client.get("/app/")
    assert page.headers["Content-Language"] == "bn"


def test_profile_rejects_bad_timezone(owner):
    response = logged_in(owner).post(
        reverse("accounts:profile"), {"full_name": "X", "language": "", "timezone": "Mars/Base"}
    )
    assert response.status_code == 200
    assert "Unknown timezone" in response.content.decode()
