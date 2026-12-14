import logging

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect
from django.views.decorators.cache import never_cache

logger = logging.getLogger(__name__)


def home(request):
    """/ sends each user to their own panel, and visitors to the login page."""
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    from apps.accounts.services import landing_url

    return redirect(landing_url(request.user))


@never_cache
def health(request):
    """For uptime checks and load balancers: database and cache must answer."""
    checks = {}
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception:  # health must never raise
        logger.exception("health: database check failed")
        checks["database"] = "error"
    try:
        cache.set("health:ping", "1", 5)
        checks["cache"] = "ok" if cache.get("health:ping") == "1" else "error"
    except Exception:
        logger.exception("health: cache check failed")
        checks["cache"] = "error"
    healthy = all(value == "ok" for value in checks.values())
    # Background workers: shown, but not part of the status code (the web server itself is fine);
    # an uptime monitor can alert on the text "stale" (docs/LAUNCH.md).
    checks["workers"] = _workers()
    return JsonResponse({"status": "ok" if healthy else "error", **checks}, status=200 if healthy else 503)


def _workers() -> str:
    try:
        from apps.ops import monitor

        ages = [monitor.heartbeat_age(queue) for queue in monitor.LIVE_QUEUES]
    except Exception:
        logger.exception("health: worker check failed")
        return "unknown"
    if all(age is None for age in ages):
        return "unknown"  # no heartbeat ever (a fresh install, or beat never ran)
    return "ok" if all(age is not None and age < monitor.HEARTBEAT_STALE for age in ages) else "stale"
