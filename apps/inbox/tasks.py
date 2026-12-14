"""Background jobs for the inbox. Sending runs on the "outbound" queue: 3 retries with a growing
delay for network trouble; then the message shows "Not sent" with the reason."""

import logging

from celery import shared_task

log = logging.getLogger(__name__)

RETRY_DELAYS = (10, 60, 300)


@shared_task(bind=True, max_retries=len(RETRY_DELAYS))
def deliver_message(self, message_id: int) -> str:
    from .services import RetryLater, deliver

    last_try = self.request.retries >= len(RETRY_DELAYS)
    try:
        return deliver(message_id, last_try=last_try)
    except RetryLater as exc:
        raise self.retry(exc=exc, countdown=RETRY_DELAYS[self.request.retries]) from exc


@shared_task
def mark_read_at_provider(message_id: int) -> None:
    from apps.channels.adapters import get_adapter
    from apps.channels.adapters.base import SendError

    from .models import Message

    message = Message.objects.select_related("channel_account").filter(pk=message_id).first()
    if message is None:
        return
    try:
        get_adapter(message.channel_account).mark_read(message)
    except SendError:
        log.info("read receipt failed for message %s", message_id)


@shared_task
def wake_snoozed() -> int:
    from .services import wake_snoozed as run

    return run()


@shared_task
def fail_stuck_messages() -> int:
    from .services import fail_stuck_messages as run

    return run()


@shared_task
def alert_unassigned() -> int:
    from .services import alert_unassigned as run

    return run()
