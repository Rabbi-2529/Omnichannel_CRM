from celery import shared_task

from . import services


@shared_task(ignore_result=True)
def expire_subscriptions() -> int:
    """Hourly (Celery beat): block companies whose subscription and grace days have ended."""
    return len(services.expire_due_subscriptions())


@shared_task(ignore_result=True)
def purge_closed_companies() -> int:
    """Daily (Celery beat): delete companies closed longer than the retention days."""
    return len(services.purge_closed_companies())
