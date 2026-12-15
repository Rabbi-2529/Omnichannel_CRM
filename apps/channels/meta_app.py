"""The platform's one Meta app (WhatsApp, Messenger and Instagram of every company).

Root types the App ID and App secret in Root -> Settings -> Meta app; META_APP_ID and META_APP_SECRET in
the server's settings are used when that is empty. The callback URL and the verify token are made here:
root only copies them into the Meta app.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.urls import reverse
from django.utils.crypto import salted_hmac

from apps.core import platform


def app_id() -> str:
    return platform.value("meta_app_id") or str(settings.META_APP_ID or "")


def app_secret() -> str:
    """The secret of the app in app_id(). Read from the database each time: secrets are never cached."""
    if platform.value("meta_app_id"):
        return platform.load().meta_app_secret
    return settings.META_APP_SECRET


def linked() -> bool:
    return bool(platform.value("meta_app_id") or (settings.META_APP_ID and settings.META_APP_SECRET))


def verify_token() -> str:
    """Meta sends it back once, when the callback URL is saved there. Made from SECRET_KEY, so it exists
    without anybody saving anything and is the same on every page and in every process."""
    made = salted_hmac("apps.channels.meta_app.verify_token", "v1", algorithm="sha256").hexdigest()[:40]
    return settings.META_VERIFY_TOKEN or made


def callback_url() -> str:
    return f"{settings.SITE_URL}{reverse('webhooks:meta')}"


def login_return_url() -> str:
    """Where Facebook sends people back after "Continue with Facebook"."""
    return f"{settings.SITE_URL}{reverse('app:settings_channel_facebook_return')}"


@dataclass(frozen=True)
class Setup:
    """What root copies into the Meta app (templates/partials/meta_app_values.html)."""

    callback_url: str
    verify_token: str
    login_return_url: str


def setup() -> Setup:
    return Setup(callback_url(), verify_token(), login_return_url())
