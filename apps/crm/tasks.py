from celery import shared_task
from django.db import transaction

from . import imports, services


@shared_task(ignore_result=True, time_limit=3600, soft_time_limit=3500, acks_late=True)
def run_contact_import(import_id: int) -> None:
    """Queue "imports": read the file in batches and write the contacts (see apps/crm/imports.py)."""
    imports.run_import(import_id)


def queue_import(record) -> None:
    transaction.on_commit(lambda: run_contact_import.apply_async(args=[record.pk], queue="imports"))


@shared_task(ignore_result=True)
def send_task_reminders() -> int:
    """Every minute (Celery beat): notify people whose task reminder time has come."""
    return services.send_due_reminders()
