from celery import shared_task

from . import jobs


@shared_task(ignore_result=True)
def billing_hourly() -> int:
    """Hourly (Celery beat): past-due periods and the reminders 7, 3 and 1 days before the end."""
    moved = jobs.mark_past_due()
    return len(moved) + jobs.send_reminders()


@shared_task(ignore_result=True)
def check_pending_payments() -> int:
    """Every 5 minutes: online payments still waiting are checked with the gateway."""
    return jobs.check_pending_payments()
