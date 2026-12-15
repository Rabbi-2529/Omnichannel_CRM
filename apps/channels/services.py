"""Connecting channels and taking in webhooks.

Webhooks: the view checks the signature, `store_webhook()` saves the raw call and answers at once;
the "inbound" queue runs `process_webhook()`, which turns it into inbox messages and ticks.
"""

from __future__ import annotations

import logging

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core import audit
from apps.core.realtime import push_to_company

from .adapters import get_adapter
from .adapters.base import ConnectError, SendError
from .adapters.meta import split_events
from .models import ChannelAccount, WebhookEvent, WebWidget

log = logging.getLogger(__name__)

# Plan feature that each channel type needs (apps.companies.models.FEATURES).
FEATURE_FOR_TYPE = {
    "webchat": "website_chat",
    "sms": "sms",
    "email": "email",
    "whatsapp": "whatsapp",
    "messenger": "messenger",
    "instagram": "instagram",
    "telegram": "telegram",
}


def channels_changed(company_id: int, channel: ChannelAccount | None = None) -> None:
    push_to_company(company_id, "channels.changed", {"id": str(channel.public_id) if channel else ""})


def live_channels(company):
    return ChannelAccount.objects.for_company(company).exclude(status=ChannelAccount.Status.DISABLED)


def check_can_add(company, channel_type: str) -> None:
    from apps.billing.limits import LimitReached, with_hint

    if not company.has_feature(FEATURE_FOR_TYPE[channel_type]):
        raise LimitReached(with_hint(_("Your plan does not include this channel.")))
    limit = company.limit("max_channels")
    if live_channels(company).count() >= limit:
        raise LimitReached(
            with_hint(
                _("Your plan allows %(limit)s channels and they are all used. Turn one off first.")
                % {"limit": limit}
            )
        )


def create_channel(
    company,
    *,
    channel_type: str,
    name: str,
    credentials: dict,
    settings: dict,
    external_id: str = "",
    by,
    request=None,
) -> ChannelAccount:
    with transaction.atomic():
        type(company).objects.select_for_update().filter(pk=company.pk).first()
        check_can_add(company, channel_type)
        channel = ChannelAccount(
            company=company,
            type=channel_type,
            name=name,
            credentials=credentials,
            settings=settings,
            external_id=external_id,
            created_by=by,
        )
        try:
            with transaction.atomic():
                channel.save()
        except IntegrityError as exc:
            raise ValidationError(
                _("This account is already connected (here or in another company).")
            ) from exc
        if channel_type == "webchat":
            WebWidget.objects.create(company=company, channel_account=channel)
        audit.log(
            "channel.created",
            actor=by,
            company=company,
            obj=channel,
            request=request,
            changes={"type": channel_type, "name": name},
        )
    channels_changed(company.pk, channel)
    return channel


def connect_and_test(channel: ChannelAccount) -> tuple[bool, str]:
    """Run the provider check; mark the channel connected or "needs attention"."""
    adapter = get_adapter(channel)
    try:
        if channel.type == "telegram" and channel.credential("bot_token"):
            bot = adapter.connect()
            channel.external_id = str(bot.get("id", ""))
            channel.settings = {**(channel.settings or {}), "username": bot.get("username", "")}
        ok, text = adapter.test_connection()
    except (ConnectError, SendError) as exc:
        ok, text = False, str(getattr(exc, "reason", exc))
    except Exception as exc:  # noqa: BLE001 - shown to the person connecting, never a 500
        log.warning("channel test failed", exc_info=True)
        ok, text = False, _("The check failed: %(error)s") % {"error": str(exc)[:200]}
    channel.last_checked_at = timezone.now()
    if channel.status != ChannelAccount.Status.DISABLED:
        channel.status = ChannelAccount.Status.CONNECTED if ok else ChannelAccount.Status.ERROR
    channel.last_error = "" if ok else str(text)[:500]
    try:
        channel.save()
    except IntegrityError:
        ok, text = False, _("This account is already connected (here or in another company).")
        ChannelAccount.objects.filter(pk=channel.pk).update(
            status=ChannelAccount.Status.ERROR,
            last_error=str(text)[:500],
            last_checked_at=channel.last_checked_at,
        )
    channels_changed(channel.company_id, channel)
    return ok, str(text)


def renew_token(channel: ChannelAccount, token: str, *, by, request=None) -> tuple[bool, str]:
    """A new access token for a channel that is connected already (the old one may have stopped)."""
    channel.credentials = {**(channel.credentials or {}), "access_token": token}
    channel.save(update_fields=["credentials", "updated_at"])
    audit.log(
        "channel.updated",
        actor=by,
        company=channel.company,
        obj=channel,
        request=request,
        changes={"name": channel.name, "secret_changed": True},
    )
    return connect_and_test(channel)


def mark_channel_error(channel: ChannelAccount, text: str) -> None:
    if channel.status == ChannelAccount.Status.DISABLED:
        return
    ChannelAccount.objects.filter(pk=channel.pk).update(
        status=ChannelAccount.Status.ERROR, last_error=str(text)[:500], last_checked_at=timezone.now()
    )
    channel.status = ChannelAccount.Status.ERROR
    channels_changed(channel.company_id, channel)


def set_enabled(channel: ChannelAccount, enabled: bool, *, by, request=None) -> None:
    company = channel.company
    with transaction.atomic():
        type(company).objects.select_for_update().filter(pk=company.pk).first()
        if enabled:
            if channel.status != ChannelAccount.Status.DISABLED:
                return
            check_can_add(company, channel.type)
            channel.status = ChannelAccount.Status.CONNECTED
            try:
                with transaction.atomic():
                    channel.save(update_fields=["status", "updated_at"])
            except IntegrityError as exc:
                raise ValidationError(_("This account is now connected somewhere else.")) from exc
        else:
            channel.status = ChannelAccount.Status.DISABLED
            channel.save(update_fields=["status", "updated_at"])
            transaction.on_commit(lambda: _safe_disconnect(channel))
        audit.log(
            "channel.enabled" if enabled else "channel.disabled",
            actor=by,
            company=company,
            obj=channel,
            request=request,
        )
    channels_changed(company.pk, channel)


def _safe_disconnect(channel: ChannelAccount) -> None:
    try:
        get_adapter(channel).on_disconnect()
    except Exception:  # noqa: BLE001
        log.warning("disconnect clean-up failed for channel %s", channel.pk, exc_info=True)


def delete_channel(channel: ChannelAccount, *, by, request=None) -> None:
    if channel.conversations.exists():
        raise ValidationError(_("This channel has conversations. Turn it off instead, so they are kept."))
    if channel.campaigns.exists():
        raise ValidationError(
            _("Campaigns were sent from this channel. Turn it off instead, so their reports are kept.")
        )
    company_id = channel.company_id
    _safe_disconnect(channel)
    audit.log("channel.deleted", actor=by, company=channel.company, obj=channel, request=request)
    channel.delete()
    channels_changed(company_id)


# --- Webhooks -------------------------------------------------------------------------------------
def store_webhook(
    provider: str,
    payload: dict,
    *,
    headers: dict | None = None,
    event_id: str = "",
    channel=None,
    company=None,
) -> WebhookEvent | None:
    """Save a webhook call and queue it. A repeated call (same provider event id) is ignored."""
    try:
        with transaction.atomic():
            event = WebhookEvent.objects.create(
                provider=provider,
                channel_account=channel,
                company=company,
                event_id=event_id[:255],
                headers=headers or {},
                payload=payload,
            )
    except IntegrityError:
        return None
    from .tasks import process_webhook_event

    transaction.on_commit(lambda: process_webhook_event.delay(event.pk))
    return event


def process_webhook(event: WebhookEvent) -> None:
    from apps.inbox import services as inbox

    pieces: list[tuple[ChannelAccount, dict]] = []
    if event.provider == "meta":
        channels = ChannelAccount.objects.select_related("company__settings").exclude(
            status=ChannelAccount.Status.DISABLED
        )
        if event.company_id:  # signed by this company's own app: it says nothing about other companies
            channels = channels.filter(company_id=event.company_id)
        for channel_type, account_id, piece in split_events(event.payload):
            channel = channels.filter(type=channel_type, external_id=account_id).first()
            if channel is None:
                log.info("meta webhook for unknown %s account %s", channel_type, account_id)
                continue
            pieces.append((channel, piece))
    elif event.channel_account_id:
        channel = event.channel_account
        if channel.status != ChannelAccount.Status.DISABLED:
            pieces.append((channel, event.payload))
    if not pieces:
        event.status = WebhookEvent.Status.IGNORED
        event.processed_at = timezone.now()
        event.save(update_fields=["status", "processed_at"])
        return
    for channel, piece in pieces:
        adapter = get_adapter(channel)
        parsed = adapter.parse_webhook(piece)
        for inbound in parsed.messages:
            if channel.type in ("messenger", "instagram") and not inbound.name and not inbound.echo:
                from apps.crm.models import ContactIdentity

                if not ContactIdentity.objects.filter(
                    company_id=channel.company_id,
                    channel_type=inbound.identity_type,
                    external_id=inbound.external_user_id,
                ).exists():
                    inbound.name = adapter.profile_name(inbound.external_user_id)
            inbox.receive(channel, inbound)
        for update in parsed.statuses:
            with transaction.atomic():
                inbox.apply_status(channel, update)
        if event.channel_account_id is None:
            event.channel_account = channel
    event.status = WebhookEvent.Status.PROCESSED
    event.processed_at = timezone.now()
    event.save(update_fields=["status", "processed_at", "channel_account"])


def save_attachment_from_provider(attachment) -> bool:
    """Fetch a customer's photo / file from the provider into private storage."""
    from django.core.files.base import ContentFile

    from apps.channels.adapters.base import kind_for_mime

    channel = attachment.message.channel_account
    content, _mime, name = get_adapter(channel).download_media(attachment)
    from apps.core import filetypes

    # The provider's label is ignored: the type comes from the file's own bytes.
    attachment.mime_type = filetypes.of_bytes(content, name or attachment.original_name)[:100]
    attachment.size = len(content)
    attachment.original_name = (name or attachment.original_name or "file")[:255]
    attachment.file.save(attachment.original_name, ContentFile(content), save=False)
    attachment.save()
    message = attachment.message
    if (
        message.kind == "file"
        and kind_for_mime(attachment.mime_type) != "file"
        and message.attachments.count() == 1
    ):
        message.kind = kind_for_mime(attachment.mime_type)
        message.save(update_fields=["kind", "updated_at"])
    from apps.inbox.services import message_status_changed

    message_status_changed(message)  # open threads redraw the message with its file
    return True
