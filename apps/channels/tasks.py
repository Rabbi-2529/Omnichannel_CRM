"""Background jobs for channels (queue "inbound" unless said otherwise)."""

import datetime as dt
import logging

from celery import shared_task
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

log = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=5)
def process_webhook_event(self, event_id: int) -> str:
    from .models import WebhookEvent
    from .services import process_webhook

    event = WebhookEvent.objects.select_related("channel_account").filter(pk=event_id).first()
    if event is None or event.status in (WebhookEvent.Status.PROCESSED, WebhookEvent.Status.IGNORED):
        return "skip"
    WebhookEvent.objects.filter(pk=event.pk).update(attempts=event.attempts + 1)
    try:
        process_webhook(event)
    except Exception as exc:
        log.exception("webhook event %s failed", event_id)
        WebhookEvent.objects.filter(pk=event.pk).update(
            status=WebhookEvent.Status.FAILED, error=str(exc)[:2000]
        )
        raise self.retry(exc=exc, countdown=min(600, 15 * 2**self.request.retries)) from exc
    return "done"


@shared_task(bind=True, max_retries=4)
def download_attachment(self, attachment_id: int) -> str:
    from apps.inbox.models import Attachment

    from .services import save_attachment_from_provider

    attachment = (
        Attachment.objects.select_related("message__channel_account").filter(pk=attachment_id).first()
    )
    if attachment is None or attachment.file:
        return "skip"
    try:
        save_attachment_from_provider(attachment)
    except Exception as exc:
        log.warning("attachment %s download failed", attachment_id, exc_info=True)
        raise self.retry(exc=exc, countdown=30 * 2**self.request.retries) from exc
    return "done"


@shared_task
def poll_email_channels() -> int:
    """Every minute: one job per live email channel (each locked, so a slow mailbox never runs twice)."""
    from .models import ChannelAccount

    ids = list(
        ChannelAccount.objects.filter(type="email")
        .exclude(status=ChannelAccount.Status.DISABLED)
        .filter(company__status__in=("trial", "active"))
        .values_list("pk", flat=True)
    )
    for channel_id in ids:
        poll_email_channel.delay(channel_id)
    return len(ids)


@shared_task
def poll_email_channel(channel_id: int) -> int:
    from apps.inbox import services as inbox

    from .adapters import get_adapter
    from .models import ChannelAccount
    from .services import channels_changed, mark_channel_error

    lock = f"email-poll:{channel_id}"
    if not cache.add(lock, 1, 300):
        return 0
    try:
        channel = ChannelAccount.objects.select_related("company__settings").filter(pk=channel_id).first()
        if channel is None or channel.status == ChannelAccount.Status.DISABLED:
            return 0
        try:
            messages, state = get_adapter(channel).fetch_new()
        except Exception as exc:  # noqa: BLE001 - shown on the channel page
            mark_channel_error(channel, f"IMAP: {exc}"[:500])
            return 0
        saved = 0
        for inbound in messages:
            if inbox.receive(channel, inbound) is not None:
                saved += 1
        settings = dict(channel.settings or {})
        settings["imap_state"] = state
        fields = {"settings": settings, "last_checked_at": timezone.now()}
        if channel.status == ChannelAccount.Status.ERROR and channel.last_error.startswith("IMAP"):
            fields.update(status=ChannelAccount.Status.CONNECTED, last_error="")
        ChannelAccount.objects.filter(pk=channel.pk).update(**fields)
        if "status" in fields:
            channels_changed(channel.company_id, channel)
        return saved
    finally:
        cache.delete(lock)


@shared_task
def poll_sms_reports() -> int:
    """Every 2 minutes: ask sms_server what happened to SMS sent in the last 2 days."""
    from apps.inbox.models import Message
    from apps.inbox.services import set_message_status

    from .adapters import get_adapter

    since = timezone.now() - dt.timedelta(days=2)
    waiting = (
        Message.objects.filter(
            channel_account__type="sms", direction="out", status="sent", sent_at__gte=since
        )
        .exclude(provider_message_id="")
        .select_related("channel_account", "conversation")
        .order_by("sent_at")[:300]
    )
    changed = 0
    for message in waiting:
        number = ((message.payload or {}).get("sms") or {}).get("number", "")
        try:
            result = get_adapter(message.channel_account).report(message.provider_message_id, number)
        except Exception:  # noqa: BLE001 - try again next round
            log.info("sms report failed for message %s", message.pk, exc_info=True)
            continue
        if not result:
            continue
        with transaction.atomic():
            if result == "delivered":
                changed += set_message_status(message, "delivered")
            elif result.startswith("failed"):
                reason = result.split(":", 1)[1] if ":" in result else ""
                changed += set_message_status(message, "failed", error=f"SMS gateway: {reason}".strip(": "))
    return changed


@shared_task
def purge_webhook_events(days: int = 30) -> int:
    from .models import WebhookEvent

    deleted, _ = WebhookEvent.objects.filter(
        received_at__lt=timezone.now() - dt.timedelta(days=days)
    ).delete()
    return deleted
