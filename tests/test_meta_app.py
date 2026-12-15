"""The platform's Meta app (Root -> Settings) and the "Continue with Facebook" button of Messenger.

Facebook is replaced by `Facebook` below (httpx.MockTransport): no test reaches the internet.
"""

import hashlib
import hmac
import json
import logging
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse

from apps.accounts import impersonation
from apps.channels import http as channel_http
from apps.channels import meta_app, meta_login
from apps.channels.models import ChannelAccount, WebhookEvent
from apps.core.models import PlatformSettings

from .conftest import logged_in

APP_ID, APP_SECRET = "4242", "test-app-secret"  # test values only
CREATE = "/app/settings/channels/add/messenger/"


class Facebook:
    """Answers like graph.facebook.com for one person who has the given pages."""

    def __init__(self, listed=(), granted=(), down=False):
        self.calls = []
        self.listed = list(listed)  # pages in me/accounts
        self.granted = dict(granted)  # pages of a Meta business: only named in the token
        self.down = down
        self.app_ok = True

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.down:
            raise httpx.ConnectError("no network")
        path = request.url.path.split("/", 2)[2]
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if path == "oauth/access_token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            assert form["client_id"] == APP_ID and form["client_secret"] == APP_SECRET
            if form.get("grant_type") == "fb_exchange_token":
                assert form["fb_exchange_token"] == "short-token"
                return httpx.Response(200, json={"access_token": "long-token"})
            assert form["redirect_uri"] == meta_app.login_return_url()
            if form["code"] != "good-code":
                return self.refuse("This authorization code has expired.")
            return httpx.Response(200, json={"access_token": "short-token"})
        if path == "me/accounts":
            assert token == "long-token"
            return httpx.Response(200, json={"data": self.listed})
        if path == "debug_token":
            assert token == f"{APP_ID}|{APP_SECRET}"
            scopes = [{"scope": "pages_messaging", "target_ids": list(self.granted)}, {"scope": "email"}]
            return httpx.Response(200, json={"data": {"granular_scopes": scopes}})
        if path == APP_ID:
            return httpx.Response(200, json={"id": APP_ID}) if self.app_ok else self.refuse("Bad app")
        if path in self.granted:
            page = self.granted[path]
            return httpx.Response(200, json=page) if page else self.refuse("No rights")
        if path == "me":  # the check after connecting, with the page's own token
            page_id = token.removeprefix("page-token-")
            return httpx.Response(200, json={"id": page_id, "name": f"Page {page_id}"})
        if path == "me/subscribed_apps":
            return httpx.Response(200, json={"success": True})
        return self.refuse(f"unknown call {path}")

    @staticmethod
    def refuse(text):
        return httpx.Response(400, json={"error": {"message": text, "code": 190}})


def page(page_id, name=None):
    return {"id": page_id, "name": name or f"Page {page_id}", "access_token": f"page-token-{page_id}"}


@pytest.fixture
def facebook():
    def install(**kwargs):
        fake = Facebook(**kwargs)
        channel_http.transport = httpx.MockTransport(fake)
        return fake

    yield install
    channel_http.transport = None


@pytest.fixture
def app(settings):
    settings.META_APP_ID, settings.META_APP_SECRET = APP_ID, APP_SECRET


@pytest.fixture
def shop(company, plan):
    plan.features = {"messenger": True, "whatsapp": True}
    plan.max_channels = 3
    plan.save()
    return company


def go_to_facebook(client) -> dict:
    """Press the button; returns the parameters Facebook gets."""
    response = client.get(reverse("app:settings_channel_facebook_start"))
    assert response.status_code == 302
    address = urlsplit(response["Location"])
    assert (address.scheme, address.netloc) == ("https", "www.facebook.com")
    return {k: v[0] for k, v in parse_qs(address.query).items()}


def come_back(client, follow=True, **params):
    return client.get(reverse("app:settings_channel_facebook_return"), params, follow=follow)


def log_in_to_facebook(client):
    return come_back(client, code="good-code", state=go_to_facebook(client)["state"])


def connect(client, page_id, **extra):
    return client.post(CREATE, {"name": "Our page", "page_id": page_id, **extra}, follow=True)


# --- Continue with Facebook -------------------------------------------------------------------------
def test_the_button_connects_a_page_without_typing_a_token(shop, owner, app, facebook, settings):
    fake = facebook(listed=[page("900", "Shop"), page("800", "Cafe")])
    client = logged_in(owner)
    assert reverse("app:settings_channel_facebook_start") in client.get(CREATE).content.decode()

    sent = go_to_facebook(client)
    assert sent["client_id"] == APP_ID and sent["response_type"] == "code"
    assert sent["redirect_uri"] == f"{settings.SITE_URL}/app/settings/channels/facebook/return/"
    assert set(sent["scope"].split(",")) == {"pages_show_list", "pages_messaging", "pages_manage_metadata"}

    form = come_back(client, code="good-code", state=sent["state"])
    assert form.redirect_chain == [(CREATE, 302)]  # the code is not left in the address bar
    html = form.content.decode()
    assert "Shop (900)" in html and "Cafe (800)" in html
    assert "page-token-" not in html and 'name="access_token"' not in html

    done = connect(client, "900")
    channel = ChannelAccount.objects.get()
    assert channel.external_id == "900" and channel.status == "connected"
    assert channel.credential("access_token") == "page-token-900"
    assert "Connected: Page 900" in done.content.decode()
    assert any(call.url.path.endswith("/me/subscribed_apps") for call in fake.calls)
    assert 'name="access_token"' in client.get(CREATE).content.decode()  # the tokens are forgotten

    for call in fake.calls:  # addresses end up in logs: no secret in them (debug_token has no other way)
        if not call.url.path.endswith("debug_token"):
            assert "token-" not in str(call.url) and APP_SECRET not in str(call.url)


def test_a_page_of_a_meta_business_is_found_through_the_token(shop, owner, app, facebook):
    """me/accounts often leaves such pages out."""
    facebook(listed=[], granted={"700": page("700", "Business page"), "701": None})
    client = logged_in(owner)
    html = log_in_to_facebook(client).content.decode()
    assert "Business page (700)" in html and "(701)" not in html
    connect(client, "700")
    assert ChannelAccount.objects.get().credential("access_token") == "page-token-700"


def test_only_a_page_facebook_gave_can_be_chosen(shop, owner, app, facebook):
    facebook(listed=[page("900")])
    client = logged_in(owner)
    log_in_to_facebook(client)
    assert connect(client, "555").status_code == 200
    assert not ChannelAccount.objects.exists()


def test_the_same_page_again_gets_a_new_token(shop, owner, app, facebook):
    facebook(listed=[page("900")])
    old = ChannelAccount.objects.create(
        company=shop, type="messenger", name="Old name", external_id="900", status="error",
        credentials={"access_token": "stopped"}, settings={"human_agent": True}, last_error="expired",
    )  # fmt: skip
    client = logged_in(owner)
    log_in_to_facebook(client)
    html = connect(client, "900").content.decode()
    assert "connected already" in html
    old.refresh_from_db()
    assert ChannelAccount.objects.count() == 1 and old.status == "connected" and old.name == "Old name"
    assert old.credential("access_token") == "page-token-900" and old.setting("human_agent") is True


def test_another_companys_page_is_not_taken_over(shop, other_company, owner, app, facebook):
    facebook(listed=[page("900")])
    theirs = ChannelAccount.objects.create(
        company=other_company, type="messenger", name="Theirs", external_id="900",
        credentials={"access_token": "theirs"},
    )  # fmt: skip
    client = logged_in(owner)
    log_in_to_facebook(client)
    assert "already connected" in connect(client, "900").content.decode()
    theirs.refresh_from_db()
    assert ChannelAccount.objects.count() == 1 and theirs.credential("access_token") == "theirs"


def test_a_return_that_was_not_started_here_is_refused(shop, owner, app, facebook):
    fake = facebook(listed=[page("900")])
    client = logged_in(owner)
    assert "took too long" in come_back(client, code="good-code", state="made-up").content.decode()
    state = go_to_facebook(client)["state"]
    assert "took too long" in come_back(client, code="good-code", state="wrong").content.decode()
    assert "took too long" in come_back(client, code="good-code", state=state).content.decode()  # used up
    state = go_to_facebook(client)["state"]
    stranger = logged_in(owner)
    assert "took too long" in come_back(stranger, code="good-code", state=state).content.decode()
    assert fake.calls == []


def test_the_pages_are_kept_shortly_encrypted_and_for_one_company(shop, owner, app, facebook, monkeypatch):
    facebook(listed=[page("900")])
    client = logged_in(owner)
    log_in_to_facebook(client)
    saved = client.session[meta_login.PAGES_KEY]
    assert "page-token" not in json.dumps(saved) and "long-token" not in json.dumps(dict(client.session))
    session = client.session
    session[meta_login.PAGES_KEY] = {**saved, "company": shop.pk + 1}
    session.save()
    assert "Page 900 (900)" not in client.get(CREATE).content.decode()

    log_in_to_facebook(client)
    later = meta_login.time.time() + meta_login.MAX_AGE + 1
    monkeypatch.setattr(meta_login.time, "time", lambda: later)
    assert "Page 900 (900)" not in client.get(CREATE).content.decode()
    assert meta_login.PAGES_KEY not in client.session


@pytest.mark.parametrize(
    ("params", "text"),
    [
        ({"error": "access_denied", "error_reason": "user_denied"}, "was cancelled"),
        ({"error_code": "1", "error_message": "<b>App not set up</b>"}, "&lt;b&gt;App not set up"),
        ({"code": "old-code"}, "authorization code has expired"),
        ({"code": "good-code"}, "Facebook gave no page"),
    ],
)
def test_what_goes_wrong_at_facebook_is_explained(shop, owner, app, facebook, params, text):
    facebook()
    client = logged_in(owner)
    html = come_back(client, state=go_to_facebook(client)["state"], **params).content.decode()
    assert text in html and 'name="access_token"' in html  # the form still works by hand


def test_facebook_down(shop, owner, app, facebook):
    facebook(down=True)
    assert "could not be reached" in log_in_to_facebook(logged_in(owner)).content.decode()


def test_the_token_can_still_be_typed(shop, owner, app, facebook):
    facebook(listed=[page("900")])
    client = logged_in(owner)
    log_in_to_facebook(client)
    by_hand = f"{CREATE}?by_hand=1"
    assert 'name="access_token"' in client.get(by_hand).content.decode()
    client.post(by_hand, {"name": "P", "page_id": "600", "access_token": "page-token-600"})
    assert ChannelAccount.objects.get().external_id == "600"


def test_a_login_configuration_replaces_the_permission_names(shop, owner, app, settings):
    settings.META_LOGIN_CONFIG_ID = "777"
    sent = go_to_facebook(logged_in(owner))
    assert sent["config_id"] == "777" and "scope" not in sent


def test_the_button_needs_the_app_and_the_permission(shop, owner, agent, settings):
    settings.META_APP_ID = settings.META_APP_SECRET = ""
    start = reverse("app:settings_channel_facebook_start")
    html = logged_in(owner).get(CREATE).content.decode()
    assert "Not available yet" in html and f'href="{start}"' not in html
    assert logged_in(owner).get(start).status_code == 404
    settings.META_APP_ID, settings.META_APP_SECRET = APP_ID, APP_SECRET
    for name in ("app:settings_channel_facebook_start", "app:settings_channel_facebook_return"):
        assert logged_in(agent).get(reverse(name)).status_code == 403
        assert Client().get(reverse(name))["Location"].startswith("/login/")


def test_provider_addresses_are_not_logged(settings):
    """httpx logs every address at INFO; Telegram's and debug_token's hold a token."""
    assert settings.LOGGING["loggers"]["httpx"]["level"] == "WARNING"
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


# --- Root -> Settings -> Meta app -------------------------------------------------------------------
def save_settings(client, **extra):
    data = {"smtp_port": 587, "smtp_security": "tls", "default_trial_days": 14}
    data |= {"closed_retention_days": 30, "grace_days": 7}
    return client.post(reverse("root:settings"), data | extra)


def verify(client, token):
    query = {"hub.mode": "subscribe", "hub.verify_token": token, "hub.challenge": "42"}
    return client.get(reverse("webhooks:meta"), query)


def test_root_copies_made_values_and_facebook_can_check_them(root_user, no_root_2fa, client, settings):
    settings.META_VERIFY_TOKEN = ""
    html = logged_in(root_user).get(reverse("root:settings")).content.decode()
    token = meta_app.verify_token()
    assert len(token) == 40 and f'value="{token}"' in html
    assert f'value="{settings.SITE_URL}/webhooks/meta/"' in html
    assert f'value="{meta_app.login_return_url()}"' in html
    assert verify(client, token).content == b"42"  # works before anything is saved
    assert verify(client, "").status_code == 403 and verify(client, "guess").status_code == 403
    settings.META_VERIFY_TOKEN = "from-env"
    assert verify(client, "from-env").content == b"42" and verify(client, token).status_code == 403


def test_the_app_is_typed_once_and_used_everywhere(
    root_user, no_root_2fa, shop, owner, facebook, client, settings
):
    settings.META_APP_ID = settings.META_APP_SECRET = ""
    facebook(listed=[page("900")])
    root = logged_in(root_user)
    body = b'{"object": "page", "entry": []}'
    signed = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()

    def deliver():
        return client.post(
            reverse("webhooks:meta"), body, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=signed
        ).status_code

    assert deliver() == 403 and not meta_app.linked()
    assert save_settings(root, meta_app_id=APP_ID, meta_app_secret=APP_SECRET).status_code == 302
    assert deliver() == 200 and WebhookEvent.objects.count() == 1
    with connection.cursor() as cursor:
        cursor.execute("SELECT meta_app_secret FROM core_platformsettings")
        assert APP_SECRET not in cursor.fetchone()[0]  # stored encrypted
    assert APP_SECRET not in root.get(reverse("root:settings")).content.decode()

    assert save_settings(root, meta_app_id=APP_ID).status_code == 302  # empty secret = keep
    assert meta_app.app_secret() == APP_SECRET
    assert "Page 900 (900)" in log_in_to_facebook(logged_in(owner)).content.decode()

    save_settings(root, meta_app_id="")
    assert PlatformSettings.objects.get().meta_app_secret == "" and not meta_app.linked()


def test_a_wrong_app_is_not_saved(root_user, no_root_2fa, facebook):
    fake = facebook()
    fake.app_ok = False
    root = logged_in(root_user)
    for data, text in (
        ({"meta_app_id": APP_ID, "meta_app_secret": "wrong"}, "does not accept this App ID"),
        ({"meta_app_id": APP_ID}, "Type the App secret too."),
        ({"meta_app_secret": "x"}, "Type the App ID too."),
        ({"meta_app_id": "my app", "meta_app_secret": "x"}, "only digits"),
    ):
        response = save_settings(root, **data)
        assert response.status_code == 200 and text in response.content.decode()
    assert not PlatformSettings.objects.exclude(meta_app_id="").exists()
    facebook(down=True)  # Facebook cannot be asked: saving still works
    assert save_settings(root, meta_app_id=APP_ID, meta_app_secret=APP_SECRET).status_code == 302


def test_company_people_do_not_see_the_verify_token(shop, owner, root_user, no_root_2fa, settings):
    settings.META_VERIFY_TOKEN = ""
    token = meta_app.verify_token()
    assert token not in logged_in(owner).get(CREATE).content.decode()
    root = logged_in(root_user)
    root.post(reverse("root:company_login_as", args=[shop.public_id, owner.public_id]))
    assert impersonation.IMPERSONATOR_SESSION_KEY in root.session
    assert token in root.get(CREATE).content.decode()
