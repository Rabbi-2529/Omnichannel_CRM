from celery import shared_task

from . import webhooks


@shared_task(ignore_result=True)
def send_delivery(delivery_id: int) -> str:
    """One attempt of one webhook delivery (retries are scheduled by retry_webhooks)."""
    return webhooks.deliver(delivery_id)


@shared_task(ignore_result=True)
def retry_webhooks() -> int:
    """Every minute: queue the deliveries whose next try is due."""
    due = webhooks.due_deliveries()
    for pk in due:
        send_delivery.delay(pk)
    return len(due)


@shared_task(ignore_result=True)
def purge_webhook_deliveries() -> int:
    """Daily: forget finished deliveries older than 30 days."""
    return webhooks.purge_old()
