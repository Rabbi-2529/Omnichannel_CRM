"""The "Continue with Facebook" button: gets a page's access token, so nobody copies tokens by hand.

    button -> Facebook asks which pages -> Facebook sends the person back with a one-time code
    -> we turn the code into a 60-day user token, and that into the tokens of their pages
    -> the connect form lists the pages; the chosen page's token is saved with the channel.

A page token made from a 60-day user token has no end date. It stops when the person changes their
Facebook password, removes the app or loses the page; then they press the button again.

Only the page tokens are kept, encrypted, in the person's session for a few minutes, until the form is
saved. The user token is never saved, and no token is ever sent to the browser.

Needed once: the company's Meta app (meta_app.py), with meta_app.login_return_url() in that app under
Facebook Login for Business -> Settings -> Valid OAuth Redirect URIs.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from urllib.parse import urlencode

import httpx
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext as _

from apps.core.crypto import decrypt_str, encrypt_str

from . import http, meta_app
from .adapters.meta import graph_url

log = logging.getLogger(__name__)

SCOPES = ("pages_show_list", "pages_messaging", "pages_manage_metadata")
STATE_KEY = "meta_login_state"
PAGES_KEY = "meta_login_pages"
MAX_AGE = 15 * 60  # seconds, for the trip to Facebook and then for filling in the form
MAX_PAGES = 200


class LoginError(Exception):
    """Shown to the person who pressed the button."""


class Unreachable(LoginError):
    """Facebook did not answer, or is in trouble itself."""


# --- To Facebook and back ---------------------------------------------------------------------------
def start(request, app: meta_app.App) -> str:
    """The Facebook address to send this person to."""
    state = secrets.token_urlsafe(32)
    request.session[STATE_KEY] = {"state": state, "company": request.company.pk, "at": time.time()}
    request.session.pop(PAGES_KEY, None)
    params = {
        "client_id": app.app_id,
        "redirect_uri": meta_app.login_return_url(),
        "state": state,
        "response_type": "code",
    }
    if app.login_config_id:  # the permissions are in the configuration
        params["config_id"] = app.login_config_id
    else:
        params["scope"] = ",".join(SCOPES)
        params["auth_type"] = "rerequest"  # ask again for what was refused last time
    return f"{settings.META_LOGIN_URL}?{urlencode(params)}"


def finish(request, app: meta_app.App) -> list[dict]:
    """Facebook sent the person back: fetch their pages and keep them for the form."""
    saved = request.session.pop(STATE_KEY, None)
    if (
        not _fresh(request, saved)
        or not request.GET.get("state")
        or not constant_time_compare(request.GET["state"], saved["state"])
    ):
        raise LoginError(_("The Facebook login took too long or was started elsewhere. Please try again."))
    if request.GET.get("error") == "access_denied":
        raise LoginError(_("The Facebook login was cancelled. Nothing was changed."))
    code = request.GET.get("code")
    if not code:
        reason = request.GET.get("error_description") or request.GET.get("error_message") or "?"
        raise LoginError(_("Facebook answered: %(error)s") % {"error": reason[:300]})
    pages = fetch_pages(app, code)
    if not pages:
        raise LoginError(
            _(
                "Facebook gave no page. Try again, choose your page and leave all permissions on. "
                "You need full control of the page."
            )
        )
    request.session[PAGES_KEY] = {
        "pages": encrypt_str(json.dumps(pages)),
        "company": request.company.pk,
        "at": time.time(),
    }
    return pages


def _fresh(request, saved) -> bool:
    return bool(saved) and saved["company"] == request.company.pk and time.time() - saved["at"] < MAX_AGE


def saved_pages(request) -> list[dict]:
    """[{"id", "name", "token"}] from a Facebook login a few minutes ago, else []."""
    saved = request.session.get(PAGES_KEY)
    if saved is None:
        return []
    if _fresh(request, saved):
        try:
            return json.loads(decrypt_str(saved["pages"]))
        except InvalidToken:  # the encryption key was changed meanwhile
            pass
    forget(request)
    return []


def forget(request) -> None:
    request.session.pop(PAGES_KEY, None)


# --- Graph API --------------------------------------------------------------------------------------
def _call(client: httpx.Client, method: str, path: str, *, token: str = "", **kwargs) -> dict:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = client.request(method, graph_url(path), headers=headers, **kwargs)
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("facebook login: %s failed (%s)", path, type(exc).__name__)
        raise Unreachable(_("Facebook could not be reached. Please try again.")) from exc
    if response.status_code >= 400 or not isinstance(data, dict) or "error" in data:
        error = data.get("error") if isinstance(data, dict) else None
        text = str(error.get("message") or "") if isinstance(error, dict) else ""
        log.warning("facebook login: %s refused: %s", path, text[:300])
        kind = Unreachable if response.status_code >= 500 else LoginError
        raise kind(
            _("Facebook answered: %(error)s") % {"error": text[:300] or f"HTTP {response.status_code}"}
        )
    return data


def app_accepted(app_id: str, app_secret: str) -> bool:
    """Do this App ID and App secret belong together? A wrong secret would refuse every message without
    anybody noticing. True when Facebook cannot be asked now: saving must not depend on it."""
    try:
        with http.client() as client:
            _call(client, "GET", app_id, token=f"{app_id}|{app_secret}", params={"fields": "id"})
    except Unreachable:
        return True
    except LoginError:
        return False
    return True


def _token(client: httpx.Client, data: dict) -> str:
    token = _call(client, "POST", "oauth/access_token", data=data).get("access_token")
    if not token:
        raise LoginError(_("Facebook gave no token. Please try again."))
    return str(token)


def fetch_pages(app: meta_app.App, code: str) -> list[dict]:
    keys = {"client_id": app.app_id, "client_secret": app.app_secret}
    with http.client() as client:
        # POST: the secret and the tokens stay out of the address, and so out of every log.
        short = _token(client, {**keys, "redirect_uri": meta_app.login_return_url(), "code": code})
        user_token = _token(client, {**keys, "grant_type": "fb_exchange_token", "fb_exchange_token": short})
        listed = _call(
            client,
            "GET",
            "me/accounts",
            token=user_token,
            params={"fields": "id,name,access_token", "limit": 100},
        )
        found = {str(page.get("id")): page for page in listed.get("data") or []}
        # Pages that belong to a Meta business are often missing from that list, although the person
        # allowed them. The token itself names every page it may use.
        for page_id in _allowed_page_ids(client, app, user_token):
            if page_id not in found and len(found) < MAX_PAGES:
                try:
                    found[page_id] = _call(
                        client, "GET", page_id, token=user_token, params={"fields": "id,name,access_token"}
                    )
                except LoginError:
                    continue  # not a page, or no rights on it
    pages = [
        {"id": page_id, "name": str(page.get("name") or page_id)[:100], "token": page["access_token"]}
        for page_id, page in found.items()
        if page.get("access_token")
    ]
    return sorted(pages, key=lambda page: page["name"].lower())


def _allowed_page_ids(client: httpx.Client, app: meta_app.App, user_token: str) -> list[str]:
    try:
        data = _call(
            client,
            "GET",
            "debug_token",
            token=f"{app.app_id}|{app.app_secret}",
            params={"input_token": user_token},
        ).get("data")
    except LoginError:
        return []
    scopes = (data or {}).get("granular_scopes") or []
    ids = [str(i) for item in scopes if item.get("scope") in SCOPES for i in item.get("target_ids") or []]
    return [i for i in dict.fromkeys(ids) if i.isdigit()]
