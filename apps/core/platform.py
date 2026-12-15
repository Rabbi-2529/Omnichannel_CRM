"""Platform settings root edits in the root panel (apps.core.models.PlatformSettings).

    from apps.core import platform
    platform.value("default_trial_days")    # cached, never a secret
    platform.load()                         # the full row, secrets decrypted (settings page, SMTP)

Only non-secret values are cached (secrets never go to Redis). Saving the settings clears the cache.
"""

from django.conf import settings
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.mail import get_connection
from django.db.models.fields.files import FieldFile
from django.db.utils import DatabaseError
from django.templatetags.static import static

CACHE_KEY = "platform-settings:v3"
CACHE_SECONDS = 300
PUBLIC_FIELDS = (
    "brand_name",
    "logo",
    "logo_has_name",
    "favicon",
    "support_email",
    "support_phone",
    "smtp_host",
    "smtp_port",
    "smtp_username",
    "smtp_security",
    "from_email",
    "sms_api_url",
    "sms_sender_id",
    "default_trial_days",
    "closed_retention_days",
    "bkash_enabled",
    "bkash_sandbox",
    "sslcommerz_enabled",
    "sslcommerz_sandbox",
    "meta_app_id",
    "invoice_from",
    "grace_days",
)


def clear_cache() -> None:
    cache.delete(CACHE_KEY)


def load():
    """The settings row with decrypted secrets (a new unsaved row with defaults if none yet)."""
    from .models import PlatformSettings

    try:
        found = PlatformSettings.objects.filter(pk=1).first()
    except DatabaseError:  # first migrate: the table does not exist yet
        found = None
    return found or PlatformSettings(pk=1)


def values() -> dict:
    found = cache.get(CACHE_KEY)
    if found is None:
        row = load()
        found = {name: _plain(getattr(row, name)) for name in PUBLIC_FIELDS}
        cache.set(CACHE_KEY, found, CACHE_SECONDS)
    return found


def _plain(value):
    """Files are cached by their stored name (a string), not as file objects."""
    return (value.name or "") if isinstance(value, FieldFile) else value


def value(name: str):
    return values()[name]


def _file_url(name: str) -> str:
    stored = value(name)
    return default_storage.url(stored) if stored else ""


def logo_url() -> str:
    """The platform logo set by root (a page path such as /media/platform/logo.png), or ""."""
    return _file_url("logo")


def favicon_url() -> str:
    """The browser tab icon set by root, else the logo, else the built-in icon."""
    return _file_url("favicon") or logo_url() or static("img/logo.svg")


def brand() -> dict:
    """Name and logo for templates and emails."""
    return {
        "brand_name": brand_name(),
        "brand_logo_url": logo_url(),
        "brand_logo_has_name": bool(value("logo_has_name")) and bool(value("logo")),
        "brand_favicon_url": favicon_url(),
    }


def brand_name() -> str:
    return value("brand_name") or settings.BRAND_NAME


def from_email() -> str:
    return value("from_email") or settings.DEFAULT_FROM_EMAIL


def mail_connection(fail_silently: bool = False):
    """SMTP from the root panel settings when a host is set, else the EMAIL_URL backend from .env."""
    if not value("smtp_host"):
        return get_connection(fail_silently=fail_silently)
    row = load()
    return get_connection(
        "django.core.mail.backends.smtp.EmailBackend",
        fail_silently=fail_silently,
        host=row.smtp_host,
        port=row.smtp_port,
        username=row.smtp_username or None,
        password=row.smtp_password or None,
        use_tls=row.smtp_security == "tls",
        use_ssl=row.smtp_security == "ssl",
        timeout=20,
    )
