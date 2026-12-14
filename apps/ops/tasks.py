from celery import shared_task
from django.conf import settings

from . import backups, exports, monitor


@shared_task
def build_export(export_id: int) -> str:
    return exports.run(export_id)


@shared_task
def purge_exports() -> int:
    return exports.purge_expired()


@shared_task(ignore_result=True)
def heartbeat(queue: str) -> None:
    """Sent to each live queue every minute: the worker that runs it proves that queue is served."""
    monitor.beat(queue)


@shared_task
def watch() -> dict:
    return monitor.watch()


@shared_task
def run_backup(trigger: str = "schedule", user_id: int | None = None) -> str:
    if trigger == "schedule" and not settings.BACKUP_ENABLED:
        return "off"
    return backups.run_backup(trigger=trigger, by=_user(user_id)).status


@shared_task
def run_drill(trigger: str = "schedule", user_id: int | None = None) -> str:
    if trigger == "schedule" and not settings.BACKUP_ENABLED:
        return "off"
    return backups.run_drill(trigger=trigger, by=_user(user_id)).status


def _user(user_id):
    if user_id is None:
        return None
    from apps.accounts.models import User

    return User.objects.filter(pk=user_id).first()
