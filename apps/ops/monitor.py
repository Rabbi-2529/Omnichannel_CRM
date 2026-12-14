"""Watching the platform: worker heartbeats, the 5-minute watch job, alerts to root.

Heartbeats: beat sends a tiny job to each live queue every minute; the worker that runs it writes
the time in the cache. A stale heartbeat means that queue's worker (or beat itself) is down.

The watch job checks the database, cache, heartbeats, queue lengths, disk space, memory, the age of
the last backup and of the last restore drill. A failing check opens an Alert and tells the root
users who may see the System page (notification and email); when it passes again the alert closes
and they are told it is fixed. An open alert is not repeated every 5 minutes.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core.realtime import push_to_root

from .models import Alert, Backup, RestoreDrill

log = logging.getLogger(__name__)

# Queues that must always have a worker (campaigns and imports may wait).
LIVE_QUEUES = ("default", "inbound", "outbound")
ALL_QUEUES = ("inbound", "outbound", "default", "campaigns", "imports")
HEARTBEAT_STALE = 300  # seconds
LAST_CHECK_KEY = "ops:watch:last"


def heartbeat_key(queue: str) -> str:
    return f"ops:heartbeat:{queue}"


def beat(queue: str) -> None:
    cache.set(heartbeat_key(queue), timezone.now().timestamp(), 24 * 3600)


def heartbeat_age(queue: str) -> float | None:
    stamp = cache.get(heartbeat_key(queue))
    return None if stamp is None else timezone.now().timestamp() - float(stamp)


@dataclass
class Check:
    key: str
    name: str
    ok: bool
    value: str = ""
    level: str = Alert.Level.WARNING
    problem: str = ""
    skipped: bool = False
    extra: dict = field(default_factory=dict)


def _queue_lengths() -> dict[str, int] | None:
    try:
        import redis

        client = redis.Redis.from_url(settings.CELERY_BROKER_URL, socket_timeout=3)
        return {queue: int(client.llen(queue)) for queue in ALL_QUEUES}
    except Exception:  # the broker is down: the worker checks will say so too
        log.warning("could not read queue lengths", exc_info=True)
        return None


def _memory() -> tuple[int, int] | None:
    """(available, total) bytes on Linux; None elsewhere."""
    try:
        values = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            name, _sep, rest = line.partition(":")
            values[name] = int(rest.strip().split()[0]) * 1024
        return values["MemAvailable"], values["MemTotal"]
    except (OSError, KeyError, ValueError, IndexError):
        return None


def _gb(n: float) -> str:
    return f"{n / 1024**3:.1f} GB"


def _ago(seconds: float) -> str:
    if seconds < 120:
        return _("%(n)s seconds ago") % {"n": int(seconds)}
    if seconds < 7200:
        return _("%(n)s minutes ago") % {"n": int(seconds // 60)}
    if seconds < 172800:
        return _("%(n)s hours ago") % {"n": int(seconds // 3600)}
    return _("%(n)s days ago") % {"n": int(seconds // 86400)}


def run_checks() -> list[Check]:
    checks: list[Check] = []

    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_database_size(current_database())")
            size = cursor.fetchone()[0]
        checks.append(Check("database", _("Database"), True, _gb(size)))
    except Exception:
        checks.append(
            Check(
                "database",
                _("Database"),
                False,
                level=Alert.Level.CRITICAL,
                problem=_("The database does not answer."),
            )
        )

    try:
        cache.set("ops:ping", "1", 10)
        ok = cache.get("ops:ping") == "1"
    except Exception:
        ok = False
    checks.append(
        Check(
            "cache",
            _("Cache (Redis)"),
            ok,
            level=Alert.Level.CRITICAL,
            problem="" if ok else _("Redis does not answer."),
        )
    )

    for queue in LIVE_QUEUES:
        age = heartbeat_age(queue)
        ok = age is not None and age < HEARTBEAT_STALE
        checks.append(
            Check(
                f"worker:{queue}",
                _("Worker for “%(queue)s”") % {"queue": queue},
                ok,
                _ago(age) if age is not None else _("never"),
                Alert.Level.CRITICAL,
                ""
                if ok
                else _(
                    "No worker took jobs from the “%(queue)s” queue for 5 minutes (or Celery beat is down)."
                )
                % {"queue": queue},
            )
        )

    lengths = _queue_lengths()
    limits = settings.ALERT_QUEUE_LIMITS
    for queue in ALL_QUEUES:
        waiting = None if lengths is None else lengths.get(queue, 0)
        limit = limits.get(queue)
        ok = waiting is None or limit is None or waiting <= limit
        checks.append(
            Check(
                f"queue:{queue}",
                _("Queue “%(queue)s”") % {"queue": queue},
                ok,
                "?" if waiting is None else _("%(n)s waiting") % {"n": waiting},
                problem=""
                if ok
                else _("%(n)s jobs are waiting in “%(queue)s” (more than %(limit)s).")
                % {"n": waiting, "queue": queue, "limit": limit},
                extra={"waiting": waiting, "limit": limit},
            )
        )

    disk_path = Path(settings.PRIVATE_MEDIA_ROOT)
    while not disk_path.exists() and disk_path != disk_path.parent:
        disk_path = disk_path.parent
    usage = shutil.disk_usage(disk_path)
    free_pct = usage.free * 100 / usage.total
    limit = settings.ALERT_DISK_FREE_PERCENT
    checks.append(
        Check(
            "disk",
            _("Disk space"),
            free_pct >= limit,
            _("%(free)s free of %(total)s (%(pct)s%%)")
            % {"free": _gb(usage.free), "total": _gb(usage.total), "pct": int(free_pct)},
            Alert.Level.CRITICAL if free_pct < limit / 2 else Alert.Level.WARNING,
            _("Only %(pct)s%% of the disk is free.") % {"pct": int(free_pct)},
            extra={"free_pct": round(free_pct, 1)},
        )
    )

    memory = _memory()
    if memory is None:
        checks.append(Check("memory", _("Memory"), True, _("not measured on this system"), skipped=True))
    else:
        available, total = memory
        pct = available * 100 / total
        limit = settings.ALERT_MEMORY_FREE_PERCENT
        checks.append(
            Check(
                "memory",
                _("Memory"),
                pct >= limit,
                _("%(free)s available of %(total)s") % {"free": _gb(available), "total": _gb(total)},
                problem=_("Only %(pct)s%% of the memory is available.") % {"pct": int(pct)},
            )
        )

    now = timezone.now()
    if not settings.BACKUP_ENABLED:
        checks.append(
            Check("backup_age", _("Last backup"), True, _("backups are turned off here"), skipped=True)
        )
        checks.append(
            Check("drill_age", _("Last restore drill"), True, _("backups are turned off here"), skipped=True)
        )
    else:
        last = Backup.objects.filter(status=Backup.Status.OK).first()
        age = (now - last.created_at).total_seconds() if last else None
        ok = age is not None and age < settings.ALERT_BACKUP_HOURS * 3600
        failed = Backup.objects.first()
        problem = _("No backup has worked in the last %(h)s hours.") % {"h": settings.ALERT_BACKUP_HOURS}
        if failed is not None and failed.status == Backup.Status.FAILED:
            problem += " " + _("Last error: %(error)s") % {"error": failed.error[:200]}
        checks.append(
            Check(
                "backup_age",
                _("Last backup"),
                ok,
                _ago(age) if age is not None else _("never"),
                Alert.Level.CRITICAL,
                problem,
            )
        )
        if last is not None and not last.uploaded and settings.BACKUP_UPLOAD_COMMAND:
            checks.append(
                Check(
                    "backup_offsite",
                    _("Off-site copy"),
                    False,
                    _("not copied"),
                    problem=_("The last backup was not copied off this server: %(error)s")
                    % {"error": last.upload_error[:200]},
                )
            )
        else:
            checks.append(
                Check(
                    "backup_offsite",
                    _("Off-site copy"),
                    bool(settings.BACKUP_UPLOAD_COMMAND),
                    _("copied") if settings.BACKUP_UPLOAD_COMMAND else _("not set up"),
                    problem=_("BACKUP_UPLOAD_COMMAND is not set: backups stay only on this server."),
                )
            )
        drill = RestoreDrill.objects.filter(status=RestoreDrill.Status.PASSED).first()
        age = (now - drill.created_at).total_seconds() if drill else None
        ok = age is not None and age < settings.ALERT_DRILL_DAYS * 86400
        checks.append(
            Check(
                "drill_age",
                _("Last restore drill"),
                ok,
                _ago(age) if age is not None else _("never"),
                problem=_("No restore drill has passed in the last %(d)s days.")
                % {"d": settings.ALERT_DRILL_DAYS},
            )
        )
    return checks


# --- Alerts --------------------------------------------------------------------------------------
def root_watchers():
    from apps.accounts.models import User

    return (
        User.objects.filter(level=User.Level.ROOT, status=User.Status.ACTIVE)
        .filter(role__company__isnull=True, role__permissions__code="root.system.view")
        .distinct()
    )


def _tell(title: str, body: str, level: str) -> None:
    from django.urls import reverse

    from apps.core.emails import queue_email
    from apps.notifications.services import notify

    link = reverse("root:system")
    for user in root_watchers():
        notify(user, title=title, body=body, link=link, kind="alert")
        if level == Alert.Level.CRITICAL or settings.ALERT_EMAIL_WARNINGS:
            queue_email(
                user.email,
                "ops_alert",
                {
                    "title": title,
                    "body": body,
                    "link": settings.SITE_URL.rstrip("/") + link,
                    "full_name": user.full_name,
                },
                language=user.language or None,
            )


def apply(checks: list[Check]) -> dict:
    """Opens alerts for failing checks and closes the ones that pass again."""
    now = timezone.now()
    opened, closed = [], []
    open_alerts = {a.key: a for a in Alert.objects.filter(resolved_at__isnull=True)}
    for check in checks:
        if check.skipped:
            continue
        alert = open_alerts.get(check.key)
        if not check.ok:
            if alert is None:
                alert = Alert.objects.create(
                    key=check.key, level=check.level, title=check.name, detail=check.problem[:500]
                )
                opened.append(alert)
                _tell(
                    _("Problem: %(name)s") % {"name": check.name},
                    check.problem,
                    check.level,
                )
            else:
                alert.last_seen_at, alert.detail = now, check.problem[:500]
                alert.save(update_fields=["last_seen_at", "detail", "updated_at"])
        elif alert is not None:
            alert.resolved_at = now
            alert.save(update_fields=["resolved_at", "updated_at"])
            closed.append(alert)
            _tell(_("Fixed: %(name)s") % {"name": check.name}, _("It works again."), Alert.Level.WARNING)
    cache.set(LAST_CHECK_KEY, now.timestamp(), 24 * 3600)
    push_to_root("root.system.changed", {"what": "watch"})  # the System page shows the new readings
    return {"opened": len(opened), "closed": len(closed)}


def watch() -> dict:
    from django.utils.translation import override

    with override(settings.LANGUAGE_CODE):
        return apply(run_checks())


def last_check_at():
    stamp = cache.get(LAST_CHECK_KEY)
    return None if stamp is None else datetime.fromtimestamp(float(stamp), tz=UTC)
