"""Settings shared by every environment. Values come from the environment (.env in development)."""

from datetime import timedelta
from pathlib import Path

from celery.schedules import crontab
from django.utils.translation import gettext_lazy as _

from config.env import BASE_DIR, env, read_dotenv

read_dotenv()

# --- Core ---------------------------------------------------------------------------------------
SECRET_KEY = env("SECRET_KEY", default="")
DEBUG = env.bool("DEBUG", default=False)
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])
CSRF_TRUSTED_ORIGINS = env.list("CSRF_TRUSTED_ORIGINS", default=[])
SITE_URL = env("SITE_URL", default="http://localhost:8100").rstrip("/")
BRAND_NAME = env("BRAND_NAME", default="Omnichannel CRM")

# Look for everyone who has not picked their own and whose company set no default (apps/core/theme.py).
# mode: auto | light | dark; color: a Tabler color name or "#rrggbb"; sidebar: dark | light | brand;
# radius: 0 | 1 | 1.5
THEME_DEFAULTS = {
    "mode": env("THEME_MODE", default="auto"),
    "color": env("THEME_COLOR", default="blue"),
    "sidebar": env("THEME_SIDEBAR", default="dark"),
    "radius": env("THEME_RADIUS", default="1"),
}

INSTALLED_APPS = [
    "daphne",  # must be first: makes `runserver` an ASGI server with WebSocket support
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "channels",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "axes",
    "django_celery_beat",
    "rest_framework",
    "drf_spectacular",
    "django_filters",
    # Our apps
    "apps.core",
    "apps.companies",
    "apps.rbac",
    "apps.accounts",
    "apps.root",
    "apps.notifications",
    "apps.company_admin",
    "apps.crm",
    "apps.channels",
    "apps.inbox",
    "apps.sales",
    "apps.tickets",
    "apps.campaigns",
    "apps.automation",
    "apps.reports",
    "apps.billing",
    "apps.api",
    "apps.ops",
    "apps.help",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.core.csp.ContentSecurityPolicyMiddleware",  # request.csp_nonce; CSP on every page
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "apps.core.middleware.CurrentCompanyMiddleware",  # request.company, company status, timezone, language
    "apps.accounts.middleware.AccountGuardMiddleware",  # forced password change and two-factor login
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "axes.middleware.AxesMiddleware",  # keep last
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.i18n",
                "django.template.context_processors.tz",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.core.context_processors.panel",
                "apps.core.csp.nonce",
                "apps.billing.context_processors.billing_notice",
            ],
        },
    },
]

# --- Database -----------------------------------------------------------------------------------
DATABASES = {
    "default": env.db("DATABASE_URL", default="postgres://crm:crm_dev_pass@127.0.0.1:5433/omnichannel_crm"),
}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=0)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
# Connection pool: always on in production (prod.py). DB_POOL=True turns it on here too, e.g. for a
# load test that should behave like production: without it every database call opens a connection.
if env.bool("DB_POOL", default=False):
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = {
        "min_size": env.int("DB_POOL_MIN", default=2),
        "max_size": env.int("DB_POOL_MAX", default=10),
    }
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Redis: one server, separate databases per job ------------------------------------------------
REDIS_URL = env("REDIS_URL", default="redis://127.0.0.1:6380/0")


def redis_db(number: int) -> str:
    """REDIS_URL with its database number replaced (redis://host:6379/0 -> redis://host:6379/<number>)."""
    base, _sep, tail = REDIS_URL.rpartition("/")
    if tail.isdigit() and base.count("/") >= 2:
        return f"{base}/{number}"
    return f"{REDIS_URL.rstrip('/')}/{number}"


CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": redis_db(0),
        "KEY_PREFIX": "crm",
    }
}
SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"

# Real time (WebSocket) over Redis
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            # channels-redis waits up to 5 s on Redis (BZPOPMIN); redis-py 8 also cuts reads after
            # 5 s by default, which dropped sockets. The read timeout must stay above 5 s.
            "hosts": [{"address": redis_db(1), "socket_timeout": 30, "socket_keepalive": True}],
            "capacity": 1500,
            "expiry": 60,
        },
    }
}
REALTIME_HEARTBEAT_SECONDS = 25  # the browser pings this often; no answer in 10 s = reconnect
PRESENCE_BACKEND = "redis"  # "memory" in tests
PRESENCE_REDIS_URL = redis_db(3)
PRESENCE_TTL_SECONDS = 70  # a connection without a ping for this long counts as gone

# --- Celery -------------------------------------------------------------------------------------
CELERY_BROKER_URL = redis_db(2)
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_TASK_DEFAULT_QUEUE = "default"
# Queues: inbound (webhooks, high), outbound (sending, high), default, campaigns (low), imports (low).
# Separate queues so bulk work never delays live chat. Routes are added by each module.
CELERY_TASK_ROUTES: dict[str, dict[str, str]] = {
    "apps.crm.tasks.run_contact_import": {"queue": "imports"},
    "apps.channels.tasks.process_webhook_event": {"queue": "inbound"},
    "apps.channels.tasks.poll_email_channel": {"queue": "inbound"},
    "apps.channels.tasks.download_attachment": {"queue": "inbound"},
    "apps.inbox.tasks.deliver_message": {"queue": "outbound"},
    "apps.inbox.tasks.mark_read_at_provider": {"queue": "outbound"},
    "apps.campaigns.tasks.*": {"queue": "campaigns"},  # never in the way of live chat
    "apps.automation.tasks.call_webhook": {"queue": "outbound"},
    "apps.api.tasks.send_delivery": {"queue": "outbound"},
    "apps.ops.tasks.build_export": {"queue": "imports"},
    "apps.ops.tasks.run_backup": {"queue": "imports"},
    "apps.ops.tasks.run_drill": {"queue": "imports"},
}
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
CELERY_BEAT_SCHEDULE = {
    "presence-sweep": {"task": "apps.notifications.tasks.presence_sweep", "schedule": 30.0},
    "expire-subscriptions": {"task": "apps.companies.tasks.expire_subscriptions", "schedule": 3600.0},
    "purge-closed-companies": {"task": "apps.companies.tasks.purge_closed_companies", "schedule": 86400.0},
    "task-reminders": {"task": "apps.crm.tasks.send_task_reminders", "schedule": 60.0},
    "email-poll": {"task": "apps.channels.tasks.poll_email_channels", "schedule": 60.0},
    "sms-reports": {"task": "apps.channels.tasks.poll_sms_reports", "schedule": 120.0},
    "inbox-wake-snoozed": {"task": "apps.inbox.tasks.wake_snoozed", "schedule": 60.0},
    "inbox-unassigned-alerts": {"task": "apps.inbox.tasks.alert_unassigned", "schedule": 60.0},
    "inbox-stuck-messages": {"task": "apps.inbox.tasks.fail_stuck_messages", "schedule": 300.0},
    "purge-webhook-events": {"task": "apps.channels.tasks.purge_webhook_events", "schedule": 86400.0},
    "sla-check": {"task": "apps.tickets.tasks.check_sla", "schedule": 60.0},
    "campaigns-due": {"task": "apps.campaigns.tasks.start_due_campaigns", "schedule": 60.0},
    "campaign-sms-reports": {"task": "apps.campaigns.tasks.poll_campaign_sms_reports", "schedule": 120.0},
    "campaign-stuck-recipients": {"task": "apps.campaigns.tasks.fail_stuck_recipients", "schedule": 300.0},
    "automation-idle": {"task": "apps.automation.tasks.run_idle_rules", "schedule": 300.0},
    "inbox-idle-resolve": {"task": "apps.automation.tasks.auto_resolve_idle", "schedule": 600.0},
    # Phase 9: report numbers (DailyStat). Reports count today themselves, so this only keeps
    # stored days fresh.
    "reports-hourly": {"task": "apps.reports.tasks.rollup_recent", "schedule": crontab(minute=5)},
    "billing-hourly": {"task": "apps.billing.tasks.billing_hourly", "schedule": crontab(minute=15)},
    "billing-payments": {"task": "apps.billing.tasks.check_pending_payments", "schedule": 300.0},
    "reports-nightly": {"task": "apps.reports.tasks.rollup_nightly", "schedule": crontab(hour=2, minute=30)},
    # Phase 11: outgoing webhooks (retries when due; finished deliveries kept 30 days)
    "webhooks-retry": {"task": "apps.api.tasks.retry_webhooks", "schedule": 60.0},
    "webhooks-purge": {
        "task": "apps.api.tasks.purge_webhook_deliveries",
        "schedule": crontab(hour=3, minute=10),
    },
    # Phase 12: heartbeats (one tiny job per live queue: proves its worker runs), the watch job,
    # backups, the monthly restore drill and removing old data exports.
    **{
        f"heartbeat-{queue}": {
            "task": "apps.ops.tasks.heartbeat",
            "schedule": 60.0,
            "args": (queue,),
            "options": {"queue": queue, "expires": 55},
        }
        for queue in ("default", "inbound", "outbound")
    },
    "ops-watch": {"task": "apps.ops.tasks.watch", "schedule": 300.0},
    "ops-backup": {"task": "apps.ops.tasks.run_backup", "schedule": crontab(hour=1, minute=40)},
    "ops-drill": {"task": "apps.ops.tasks.run_drill", "schedule": crontab(day_of_month=2, hour=4, minute=20)},
    "ops-purge-exports": {"task": "apps.ops.tasks.purge_exports", "schedule": crontab(hour=3, minute=40)},
}
# Automation and API webhooks may only call public internet addresses (never this server's network).
AUTOMATION_ALLOW_PRIVATE_WEBHOOKS = env.bool("AUTOMATION_ALLOW_PRIVATE_WEBHOOKS", default=False)

# --- Public API (phase 11) ----------------------------------------------------------------------
API_RATE_LIMIT = env("API_RATE_LIMIT", default="120/min")  # per key
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["apps.api.auth.ApiKeyAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["apps.api.auth.ApiAccess"],
    "DEFAULT_THROTTLE_CLASSES": ["apps.api.auth.KeyRateThrottle"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_PAGINATION_CLASS": "apps.api.pagination.Pagination",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.api.errors.handler",
    "UNAUTHENTICATED_USER": None,
    "COERCE_DECIMAL_TO_STRING": True,
}
SPECTACULAR_SETTINGS = {
    "TITLE": "CRM API",
    "DESCRIPTION": "Contacts, conversations, messages, deals and tickets of one company. "
    "Authenticate with an API key: Authorization: Bearer <key>.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SCHEMA_PATH_PREFIX": r"/api/v1",
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_GENERATE_CHOICE_DESCRIPTION": False,
}

# --- Channels (phases 5 and 6) ------------------------------------------------------------------
# Each company has its own Meta app (apps/channels/meta_app.py). These are for an optional shared one, for
# companies without their own. Its webhook: <SITE_URL>/webhooks/meta/
META_APP_ID = env("META_APP_ID", default="")
META_APP_SECRET = env("META_APP_SECRET", default="")  # checks X-Hub-Signature-256 on every webhook
META_VERIFY_TOKEN = env("META_VERIFY_TOKEN", default="")  # the "verify token" typed in the Meta app
META_GRAPH_URL = env("META_GRAPH_URL", default="https://graph.facebook.com/v23.0")
# "Continue with Facebook" on the Messenger form (apps/channels/meta_login.py). The configuration ID
# (Meta app -> Facebook Login for Business -> Configurations) is optional: without it the button asks
# for the permissions by name.
META_LOGIN_URL = env(
    "META_LOGIN_URL",
    default=f"https://www.facebook.com/{META_GRAPH_URL.rstrip('/').rpartition('/')[2]}/dialog/oauth",
)
META_LOGIN_CONFIG_ID = env("META_LOGIN_CONFIG_ID", default="")
TELEGRAM_API_URL = env("TELEGRAM_API_URL", default="https://api.telegram.org")
INBOX_MAX_UPLOAD_MB = env.int("INBOX_MAX_UPLOAD_MB", default=16)

# Online payment (Phase 10). Root turns the gateways on and types the merchant details in
# Root -> Settings; these are only the addresses. Sandbox = test money only.
BKASH_SANDBOX_URL = env("BKASH_SANDBOX_URL", default="https://tokenized.sandbox.bka.sh/v1.2.0-beta")
BKASH_LIVE_URL = env("BKASH_LIVE_URL", default="https://tokenized.pay.bka.sh/v1.2.0-beta")
SSLCOMMERZ_SANDBOX_URL = env("SSLCOMMERZ_SANDBOX_URL", default="https://sandbox.sslcommerz.com")
SSLCOMMERZ_LIVE_URL = env("SSLCOMMERZ_LIVE_URL", default="https://securepay.sslcommerz.com")

# --- Users and login ----------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",  # lockout after repeated wrong passwords
    "apps.accounts.backends.EmailBackend",
]
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "accounts:login"

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_RESET_TIMEOUT = 60 * 60 * 2  # reset links work for 2 hours

REQUIRE_2FA_FOR_ROOT = env.bool("REQUIRE_2FA_FOR_ROOT", default=True)
INVITE_EXPIRY_HOURS = 72
OTP_TOTP_ISSUER = BRAND_NAME

# django-axes: 5 wrong passwords for the same email from the same IP = locked for 15 minutes
AXES_FAILURE_LIMIT = 5
AXES_COOLOFF_TIME = timedelta(minutes=15)
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_USERNAME_FORM_FIELD = "email"
AXES_RESET_ON_SUCCESS = True
AXES_DISABLE_ACCESS_LOG = True  # our own LoginLog keeps the history
AXES_LOCKOUT_TEMPLATE = "accounts/locked_out.html"
AXES_IPWARE_PROXY_COUNT = env.int("PROXY_COUNT", default=0)
AXES_IPWARE_META_PRECEDENCE_ORDER = ["HTTP_X_FORWARDED_FOR", "REMOTE_ADDR"]

# Number of reverse proxies (Nginx) in front of the app; used to read the real client IP.
PROXY_COUNT = env.int("PROXY_COUNT", default=0)

SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=60 * 60 * 12)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"

# Content-Security-Policy (apps/core/csp.py). Report-only logs what would be blocked, blocks nothing.
CSP_ENABLED = env.bool("CSP_ENABLED", default=True)
CSP_REPORT_ONLY = env.bool("CSP_REPORT_ONLY", default=False)
# More places forms may send the browser to (payment pages on other hosts than the API address).
CSP_FORM_ACTION_EXTRA = env.list(
    "CSP_FORM_ACTION_EXTRA",
    default=["https://*.bkash.com", "https://*.bka.sh", "https://*.sslcommerz.com"],
)

# --- Encryption of secrets in the database ------------------------------------------------------
FIELD_ENCRYPTION_KEY = env("FIELD_ENCRYPTION_KEY", default="")

# --- Language and time --------------------------------------------------------------------------
LANGUAGE_CODE = "en"
LANGUAGES = [("en", _("English")), ("bn", _("Bangla"))]
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_I18N = True
TIME_ZONE = env("TIME_ZONE", default="Asia/Dhaka")  # default display zone; data is stored in UTC
CELERY_TIMEZONE = TIME_ZONE  # crontab times of CELERY_BEAT_SCHEDULE are in this zone
USE_TZ = True

# --- Static and uploaded files ------------------------------------------------------------------
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))
# Contact imports, error files and exports: never served as files, only through views that check
# the company and the permission. Keep this folder out of the web server's reach.
PRIVATE_MEDIA_ROOT = Path(env("PRIVATE_MEDIA_ROOT", default=str(BASE_DIR / "private_media")))
PRIVATE_STORAGE = {
    "BACKEND": "django.core.files.storage.FileSystemStorage",
    "OPTIONS": {"location": PRIVATE_MEDIA_ROOT, "base_url": "/private-files-are-not-served/"},
}
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "private": PRIVATE_STORAGE,
}
# Nginx sends private files (apps/core/files.py): its internal location for PRIVATE_MEDIA_ROOT.
# Empty = Django sends them itself (development).
PRIVATE_MEDIA_ACCEL_PREFIX = env("PRIVATE_MEDIA_ACCEL_PREFIX", default="")
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

# --- Email --------------------------------------------------------------------------------------
vars().update(env.email_url("EMAIL_URL", default="consolemail://"))
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default=f"{BRAND_NAME} <no-reply@localhost>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

ENABLE_DJANGO_ADMIN = env.bool("ENABLE_DJANGO_ADMIN", default=False)

# --- Backups and monitoring (Phase 12, apps/ops) ------------------------------------------------
# Daily encrypted backup of the database and uploaded files (apps/ops/backups.py). Without a key
# no backup runs. Make a key with `python manage.py backup --new-key` and keep a copy off the server.
BACKUP_ENCRYPTION_KEY = env("BACKUP_ENCRYPTION_KEY", default="")
BACKUP_ENABLED = env.bool("BACKUP_ENABLED", default=bool(BACKUP_ENCRYPTION_KEY))
BACKUP_DIR = Path(env("BACKUP_DIR", default=str(BASE_DIR / "backups")))
BACKUP_KEEP_DAYS = env.int("BACKUP_KEEP_DAYS", default=30)
# How pg_dump / pg_restore are started: empty = from PATH; "docker exec -i <container>" = inside it.
BACKUP_PG_PREFIX = env("BACKUP_PG_PREFIX", default="")
# Where those tools reach the database (default: as in DATABASE_URL; inside its container: 127.0.0.1, 5432).
BACKUP_PG_HOST = env("BACKUP_PG_HOST", default="")
BACKUP_PG_PORT = env("BACKUP_PG_PORT", default="")
# Copies each new backup off this server; {path} is the file. Example (rclone):
#   rclone copy {path} offsite:crm-backups
BACKUP_UPLOAD_COMMAND = env("BACKUP_UPLOAD_COMMAND", default="")
# Removes old off-site copies, run after each backup. Example:
#   rclone delete offsite:crm-backups --min-age 30d
BACKUP_PRUNE_COMMAND = env("BACKUP_PRUNE_COMMAND", default="")

# The watch job (every 5 minutes) alerts root when these are crossed.
ALERT_DISK_FREE_PERCENT = env.int("ALERT_DISK_FREE_PERCENT", default=15)
ALERT_MEMORY_FREE_PERCENT = env.int("ALERT_MEMORY_FREE_PERCENT", default=10)
ALERT_BACKUP_HOURS = env.int("ALERT_BACKUP_HOURS", default=26)
ALERT_DRILL_DAYS = env.int("ALERT_DRILL_DAYS", default=35)
ALERT_EMAIL_WARNINGS = env.bool("ALERT_EMAIL_WARNINGS", default=False)  # critical ones are always emailed
ALERT_QUEUE_LIMITS = {
    "inbound": env.int("ALERT_QUEUE_INBOUND", default=500),
    "outbound": env.int("ALERT_QUEUE_OUTBOUND", default=500),
    "default": env.int("ALERT_QUEUE_DEFAULT", default=1000),
    "campaigns": env.int("ALERT_QUEUE_CAMPAIGNS", default=50000),
    "imports": env.int("ALERT_QUEUE_IMPORTS", default=100),
}

# --- Logging ------------------------------------------------------------------------------------
LOG_LEVEL = env("LOG_LEVEL", default="INFO")
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "plain"},
    },
    "root": {"handlers": ["console"], "level": LOG_LEVEL},
    "loggers": {
        "django": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "apps": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        # At INFO httpx logs the full address of every call; some hold a token (Telegram, Meta).
        "httpx": {"level": "WARNING"},
    },
}
