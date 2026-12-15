"""The Meta app behind WhatsApp, Messenger and Instagram: each company has its own.

The company copies two values that are made here into its app (its own callback URL and verify token) and
types the App ID and App secret of the app under Settings -> Channels. What arrives at a company's callback
URL is checked with that company's App secret and can only reach that company's channels.

META_APP_ID and META_APP_SECRET in the server's settings are optional: one app for every company that has
none of its own, with the shared callback URL /webhooks/meta/ and META_VERIFY_TOKEN.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.urls import reverse
from django.utils.crypto import salted_hmac

from .models import MetaApp


@dataclass(frozen=True)
class App:
    app_id: str
    app_secret: str
    login_config_id: str = ""  # Facebook Login for Business configuration (shared app only)


def own(company) -> MetaApp | None:
    return MetaApp.objects.for_company(company).first()


def for_company(company) -> App | None:
    """The app this company's pages and numbers are connected with."""
    row = own(company)
    if row:
        return App(row.app_id, row.app_secret)
    if settings.META_APP_ID and settings.META_APP_SECRET:
        return App(str(settings.META_APP_ID), settings.META_APP_SECRET, settings.META_LOGIN_CONFIG_ID)
    return None


def verify_token(company) -> str:
    """Meta sends it back once, when the callback URL is saved there. Made from SECRET_KEY and the company,
    so it exists without anybody saving anything."""
    return salted_hmac(
        "apps.channels.meta_app.verify_token", str(company.public_id), algorithm="sha256"
    ).hexdigest()[:40]


def callback_url(company) -> str:
    return f"{settings.SITE_URL}{reverse('webhooks:meta_company', args=[company.public_id])}"


def login_return_url() -> str:
    """Where Facebook sends people back after "Continue with Facebook" (the same for every company)."""
    return f"{settings.SITE_URL}{reverse('app:settings_channel_facebook_return')}"


@dataclass(frozen=True)
class Setup:
    """For templates/channels/settings/_meta_app.html."""

    callback_url: str
    verify_token: str
    login_return_url: str
    linked: bool


def setup(company) -> Setup:
    return Setup(callback_url(company), verify_token(company), login_return_url(), own(company) is not None)
