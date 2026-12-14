"""Campaigns: who gets it, sending in the background, delivery, replies and opt-outs.

Flow
  draft -> (schedule) -> preparing: the recipient list is built once from the audience
  (contacts with a number / email, one per address, opted-out contacts skipped)
  -> running: batches of `rate_per_minute` recipients, one batch a minute, on the "campaigns"
  queue (live chat runs on other queues and never waits behind a campaign) -> done.

  SMS: recipients with the same text go in one sms_server call (100 numbers at most); delivery
  reports are fetched by the "campaign-sms-reports" job. WhatsApp: one template message each;
  statuses come with Meta's webhooks. Email: one email each with its own unsubscribe link.

Opt-out
  - The STOP keyword (STOP, UNSUBSCRIBE, বন্ধ, ...) on any channel; START undoes it.
  - The unsubscribe link (/u/<id>/) in SMS (optional) and every email (also as the
    List-Unsubscribe header, one click in Gmail and others).
  - Opted-out contacts are skipped by every later campaign of that kind of channel.

Live updates: campaigns.changed {id}  the campaign list and the campaign page (progress, totals).
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import smtplib
import time

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, QuerySet
from django.db.models.functions import Lower, Trim
from django.http import QueryDict
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, linebreaks
from django.utils.translation import gettext as _

from apps.channels.adapters import get_adapter
from apps.channels.adapters.base import SendError
from apps.channels.models import ChannelAccount
from apps.core.realtime import push_to_company
from apps.crm.models import Contact

from .models import Campaign, CampaignRecipient, OptOut

log = logging.getLogger(__name__)

STOP_WORDS = {"STOP", "STOPALL", "UNSUBSCRIBE", "CANCEL", "END", "QUIT", "বন্ধ", "বন্ধ করুন"}
START_WORDS = {"START", "UNSTOP", "SUBSCRIBE", "চালু"}
SMS_GROUP = 100  # numbers per sms_server call
MAX_BATCH = 1000  # recipients per minute at most, whatever the setting
REPLY_WINDOW = dt.timedelta(days=7)  # a reply this soon after a campaign counts for it
REPORT_DAYS = 2
STUCK_AFTER = dt.timedelta(minutes=10)
PLACEHOLDERS = re.compile(r"\{(name|first_name|company|unsubscribe)\}")


def campaigns_changed(campaign: Campaign) -> None:
    push_to_company(campaign.company_id, "campaigns.changed", {"id": str(campaign.public_id)})


def address_field(channel_type: str) -> str:
    return "email" if channel_type == "email" else "mobile"


def campaign_channels(company) -> QuerySet:
    """Channels a campaign can use: SMS, WhatsApp and email, not turned off."""
    return (
        ChannelAccount.objects.for_company(company)
        .filter(type__in=("sms", "whatsapp", "email"))
        .exclude(status=ChannelAccount.Status.DISABLED)
        .order_by("type", "name")
    )


# --- Audience -------------------------------------------------------------------------------------
def _filters(campaign: Campaign) -> dict:
    if campaign.audience_snapshot:
        return dict(campaign.audience_snapshot)
    if campaign.audience == Campaign.Audience.SEGMENT and campaign.segment_id:
        return dict(campaign.segment.filters or {})
    if campaign.audience == Campaign.Audience.TAG and campaign.tag_id:
        return {"tag": str(campaign.tag.public_id)}
    return {}


def audience(campaign: Campaign) -> QuerySet:
    """The contacts the campaign is for (before opt-outs and missing addresses)."""
    from apps.crm.views import filter_contacts

    contacts = Contact.objects.for_company(campaign.company).alive()
    if (
        campaign.audience == Campaign.Audience.SEGMENT
        and not campaign.segment_id
        and not campaign.audience_snapshot
    ):
        return contacts.none()  # the saved view was deleted
    if campaign.audience == Campaign.Audience.TAG and not campaign.tag_id and not campaign.audience_snapshot:
        return contacts.none()
    params = QueryDict(mutable=True)
    params.update(_filters(campaign))
    user = campaign.created_by
    return filter_contacts(contacts, params, user, campaign.company).distinct()


def opted_out_ids(company, channel_type: str) -> QuerySet:
    return OptOut.objects.for_company(company).filter(channel_type=channel_type).values("contact_id")


def _said_no(company, channel_type: str) -> Q:
    """Contacts who said no on this channel (STOP kept on the contact, or an OptOut row)."""
    return Q(pk__in=opted_out_ids(company, channel_type)) | Q(opted_out__contains=[channel_type])


def _address_expr(channel_type: str):
    field = address_field(channel_type)
    return Lower(Trim(field)) if channel_type == "email" else Trim(field)


def blocked_addresses(company, channel_type: str) -> QuerySet:
    """Numbers / emails that said no: a "no" holds for the address, whichever contact record
    (a duplicate, a deleted one) it is on."""
    field = address_field(channel_type)
    return (
        Contact.objects.for_company(company)
        .exclude(**{field: ""})
        .filter(_said_no(company, channel_type))
        .annotate(_address=_address_expr(channel_type))
        .values("_address")
    )


def estimate(campaign: Campaign) -> dict:
    """How many it would reach now: {total, reachable, opted_out, no_address, duplicates}.
    Counted like prepare(): an address that said no is skipped for every contact that has it,
    and an address shared by several contacts is sent to once."""
    channel_type = campaign.channel_type
    field = address_field(channel_type)
    contacts = audience(campaign).order_by()
    total = contacts.count()
    no_address = contacts.filter(**{field: ""}).count()
    said_no = _said_no(campaign.company, channel_type) | Q(
        _address__in=blocked_addresses(campaign.company, channel_type)
    )
    with_address = contacts.exclude(**{field: ""}).annotate(_address=_address_expr(channel_type))
    opted = with_address.filter(said_no).count()
    distinct = with_address.exclude(said_no).values("_address").distinct().count()
    left = max(0, total - no_address - opted)
    return {
        "total": total,
        "no_address": no_address,
        "opted_out": opted,
        "duplicates": max(0, left - distinct),
        "reachable": distinct,
    }


# --- Text -----------------------------------------------------------------------------------------
def unsubscribe_url(recipient: CampaignRecipient | None) -> str:
    code = recipient.short_id if recipient is not None else "AAAAAAAAAAAAAAAAAAAAAA"
    return f"{settings.SITE_URL}{reverse('public:unsubscribe', args=[code])}"


def render_text(
    campaign: Campaign, contact: Contact | None, recipient: CampaignRecipient | None = None
) -> str:
    name = contact.full_name if contact is not None else _("Customer")
    values = {
        "name": name,
        "first_name": (name.split() or [name])[0],
        "company": campaign.company.name,
        "unsubscribe": unsubscribe_url(recipient),
    }
    text = PLACEHOLDERS.sub(lambda m: values[m.group(1)], campaign.body or "")
    if (
        campaign.channel_type == "sms"
        and campaign.add_optout_link
        and "{unsubscribe}" not in (campaign.body or "")
    ):
        text = f"{text}\n{_('Stop:')} {values['unsubscribe']}"
    return text.strip()


def is_personal(campaign: Campaign) -> bool:
    """Is the text different for each recipient? (Else SMS goes 100 numbers per call.)"""
    if campaign.channel_type == "sms" and campaign.add_optout_link:
        return True  # everyone has their own unsubscribe link
    return any(p in (campaign.body or "") for p in ("{name}", "{first_name}", "{unsubscribe}"))


def render_variables(campaign: Campaign, contact: Contact | None) -> list[str]:
    name = contact.full_name if contact is not None else _("Customer")
    values = {"name": name, "first_name": (name.split() or [name])[0], "company": campaign.company.name}
    return [
        PLACEHOLDERS.sub(lambda m: values.get(m.group(1), ""), str(v))
        for v in campaign.template_variables or []
    ]


def render_email(
    campaign: Campaign, contact: Contact | None, recipient: CampaignRecipient | None
) -> tuple[str, str]:
    text = render_text(campaign, contact, recipient)
    url = unsubscribe_url(recipient)
    footer_text = _("You get this email from %(company)s. Unsubscribe: %(url)s") % {
        "company": campaign.company.name,
        "url": url,
    }
    html = (
        '<div style="font-family:Arial,sans-serif;font-size:15px;line-height:1.5;color:#111827">'
        f"{linebreaks(escape(text))}</div>"
        '<p style="font-family:Arial,sans-serif;font-size:12px;color:#6b7280;margin-top:28px">'
        f"{escape(_('You get this email from %(company)s.') % {'company': campaign.company.name})} "
        f'<a href="{escape(url)}" style="color:#6b7280">{escape(_("Unsubscribe"))}</a></p>'
    )
    return f"{text}\n\n-- \n{footer_text}", html


# --- Start, stop ----------------------------------------------------------------------------------
class CampaignError(Exception):
    """Cannot do that now; the text is for the user."""


def check_ready(campaign: Campaign) -> None:
    channel = campaign.channel_account
    if channel.status == ChannelAccount.Status.DISABLED:
        raise CampaignError(_("The channel of this campaign is turned off."))
    if not campaign.company.has_feature("campaigns"):
        raise CampaignError(_("Campaigns are not part of your plan."))
    if campaign.channel_type == "whatsapp":
        if campaign.template is None:
            raise CampaignError(_("Choose an approved WhatsApp template."))
        if campaign.template.status != campaign.template.Status.APPROVED:
            raise CampaignError(_("The WhatsApp template is not approved (any more)."))
    elif not (campaign.body or "").strip():
        raise CampaignError(_("Write the message first."))
    if campaign.channel_type == "email" and not (campaign.subject or "").strip():
        raise CampaignError(_("Write the subject first."))
    if campaign.audience == Campaign.Audience.SEGMENT and campaign.segment_id is None:
        raise CampaignError(_("Choose who gets it."))
    if campaign.audience == Campaign.Audience.TAG and campaign.tag_id is None:
        raise CampaignError(_("Choose who gets it."))


def check_allowance(campaign: Campaign) -> None:
    """A campaign may not start when this month's messages cannot cover it (Phase 10)."""
    from apps.billing import limits

    wanted = estimate(campaign)["reachable"]
    left = limits.messages_left(campaign.company)
    if wanted > left:
        raise CampaignError(
            limits.with_hint(
                _(
                    "This campaign would send %(wanted)s messages, but only %(left)s of this month's "
                    "%(limit)s are left."
                )
                % {
                    "wanted": f"{wanted:,}",
                    "left": f"{left:,}",
                    "limit": f"{campaign.company.limit('monthly_messages'):,}",
                }
            )
        )


def launch(campaign: Campaign, *, by, at: dt.datetime | None = None) -> Campaign:
    """Send now, or at `at`."""
    if not campaign.is_editable:
        raise CampaignError(_("This campaign was already started."))
    check_ready(campaign)
    check_allowance(campaign)
    if at is not None and at > timezone.now() + dt.timedelta(minutes=1):
        campaign.status = Campaign.Status.SCHEDULED
        campaign.scheduled_at = at
        campaign.save(update_fields=["status", "scheduled_at", "updated_at"])
        campaigns_changed(campaign)
        return campaign
    campaign.status = Campaign.Status.PREPARING
    campaign.scheduled_at = campaign.scheduled_at or timezone.now()
    campaign.started_at = timezone.now()
    campaign.error = ""
    campaign.save(update_fields=["status", "scheduled_at", "started_at", "error", "updated_at"])
    from .tasks import prepare_campaign

    transaction.on_commit(lambda: prepare_campaign.delay(campaign.pk))
    campaigns_changed(campaign)
    return campaign


def unschedule(campaign: Campaign) -> None:
    if campaign.status == Campaign.Status.SCHEDULED:
        campaign.status = Campaign.Status.DRAFT
        campaign.save(update_fields=["status", "updated_at"])
        campaigns_changed(campaign)


def pause(campaign: Campaign) -> bool:
    updated = Campaign.objects.filter(pk=campaign.pk, status=Campaign.Status.RUNNING).update(
        status=Campaign.Status.PAUSED, updated_at=timezone.now()
    )
    if updated:
        campaign.status = Campaign.Status.PAUSED
        campaigns_changed(campaign)
    return bool(updated)


def resume(campaign: Campaign) -> bool:
    check_ready(campaign)
    updated = Campaign.objects.filter(pk=campaign.pk, status=Campaign.Status.PAUSED).update(
        status=Campaign.Status.RUNNING, error="", updated_at=timezone.now()
    )
    if updated:
        campaign.status = Campaign.Status.RUNNING
        _queue_batch(campaign.pk)
        campaigns_changed(campaign)
    return bool(updated)


def cancel(campaign: Campaign) -> bool:
    updated = Campaign.objects.filter(
        pk=campaign.pk,
        status__in=[
            Campaign.Status.SCHEDULED,
            Campaign.Status.RUNNING,
            Campaign.Status.PAUSED,
            Campaign.Status.PREPARING,
        ],
    ).update(status=Campaign.Status.CANCELLED, finished_at=timezone.now(), updated_at=timezone.now())
    if updated:
        campaign.refresh_from_db()
        campaigns_changed(campaign)
    return bool(updated)


def start_due(now: dt.datetime | None = None) -> int:
    """Scheduled campaigns whose time has come (the "campaigns-due" job, every minute)."""
    now = now or timezone.now()
    count = 0
    for campaign in Campaign.objects.filter(status=Campaign.Status.SCHEDULED, scheduled_at__lte=now)[:50]:
        updated = Campaign.objects.filter(pk=campaign.pk, status=Campaign.Status.SCHEDULED).update(
            status=Campaign.Status.PREPARING, started_at=now, updated_at=now
        )
        if updated:
            from .tasks import prepare_campaign

            prepare_campaign.delay(campaign.pk)
            campaigns_changed(campaign)
            count += 1
    return count


# --- Recipients -----------------------------------------------------------------------------------
def _normalize(address: str, channel_type: str) -> str:
    return address.strip().lower() if channel_type == "email" else address.strip()


def prepare(campaign_id: int) -> int:
    """Build the recipient list (once). Returns how many will be sent to."""
    campaign = Campaign.objects.select_related(
        "company", "channel_account", "segment", "tag", "created_by"
    ).get(pk=campaign_id)
    if campaign.status != Campaign.Status.PREPARING:
        return 0
    channel_type = campaign.channel_type
    field = address_field(channel_type)
    if not campaign.audience_snapshot:
        campaign.audience_snapshot = _filters(campaign)
        Campaign.objects.filter(pk=campaign.pk).update(audience_snapshot=campaign.audience_snapshot)
    opted = set(opted_out_ids(campaign.company, channel_type).values_list("contact_id", flat=True))
    blocked = set(blocked_addresses(campaign.company, channel_type).values_list("_address", flat=True))
    done = set(campaign.recipients.values_list("contact_id", flat=True))  # a retried job goes on
    seen = set(campaign.recipients.exclude(address="").values_list("address", flat=True))
    rows = []
    contacts = audience(campaign).order_by("pk").values_list("pk", field, "opted_out")
    for contact_id, raw, opted_list in contacts.iterator(chunk_size=2000):
        if contact_id in done:
            continue
        address = _normalize(raw or "", channel_type)
        status, reason = CampaignRecipient.Status.PENDING, ""
        if not address:
            status, reason = CampaignRecipient.Status.SKIPPED, CampaignRecipient.Skip.NO_ADDRESS
        elif contact_id in opted or channel_type in (opted_list or []) or address in blocked:
            status, reason = CampaignRecipient.Status.SKIPPED, CampaignRecipient.Skip.OPTED_OUT
        elif address in seen:
            status, reason = CampaignRecipient.Status.SKIPPED, CampaignRecipient.Skip.DUPLICATE
        seen.add(address)
        rows.append(
            CampaignRecipient(
                company_id=campaign.company_id,
                campaign=campaign,
                contact_id=contact_id,
                address=address,
                status=status,
                skip_reason=reason,
            )
        )
        if len(rows) >= 2000:
            CampaignRecipient.objects.bulk_create(rows, ignore_conflicts=True)
            rows = []
    if rows:
        CampaignRecipient.objects.bulk_create(rows, ignore_conflicts=True)
    updated = Campaign.objects.filter(pk=campaign.pk, status=Campaign.Status.PREPARING).update(
        status=Campaign.Status.RUNNING, updated_at=timezone.now()
    )
    refresh_totals(campaign)
    if updated:
        _queue_batch(campaign.pk)
    return campaign.to_send


def _queue_batch(campaign_id: int, delay: float = 0) -> None:
    from .tasks import send_campaign_batch

    if delay > 0:
        transaction.on_commit(lambda: send_campaign_batch.apply_async((campaign_id,), countdown=delay))
    else:
        transaction.on_commit(lambda: send_campaign_batch.delay(campaign_id))


def refresh_totals(campaign: Campaign) -> Campaign:
    """Count from the recipient rows (so totals are always right, even after retries)."""
    rows = dict(campaign.recipients.values_list("status").annotate(n=Count("id")).order_by())
    extra = campaign.recipients.aggregate(
        replied=Count("id", filter=Q(replied_at__isnull=False)),
        optout=Count("id", filter=Q(opted_out_at__isnull=False)),
    )
    S = CampaignRecipient.Status
    values = {
        "recipients_count": sum(rows.values()),
        "sent_count": rows.get(S.SENT, 0) + rows.get(S.DELIVERED, 0) + rows.get(S.READ, 0),
        "delivered_count": rows.get(S.DELIVERED, 0) + rows.get(S.READ, 0),
        "read_count": rows.get(S.READ, 0),
        "failed_count": rows.get(S.FAILED, 0),
        "skipped_count": rows.get(S.SKIPPED, 0),
        "replied_count": extra["replied"],
        "optout_count": extra["optout"],
    }
    Campaign.objects.filter(pk=campaign.pk).update(**values, updated_at=timezone.now())
    for key, value in values.items():
        setattr(campaign, key, value)
    campaigns_changed(campaign)
    return campaign


def send_batch(campaign_id: int) -> str:
    """Send one batch (one minute's worth). Queues the next batch itself."""
    started = time.monotonic()
    campaign = Campaign.objects.select_related("company", "channel_account", "template").get(pk=campaign_id)
    if campaign.status != Campaign.Status.RUNNING:
        return campaign.status
    size = max(1, min(campaign.rate_per_minute or 1, MAX_BATCH))
    with transaction.atomic():
        ids = list(
            CampaignRecipient.objects.select_for_update(skip_locked=True)
            .filter(campaign=campaign, status=CampaignRecipient.Status.PENDING)
            .order_by("id")
            .values_list("id", flat=True)[:size]
        )
        CampaignRecipient.objects.filter(pk__in=ids).update(status=CampaignRecipient.Status.SENDING)
    if not ids:
        _finish_if_done(campaign)
        return "done"
    from apps.billing import limits

    granted = limits.reserve_messages(campaign.company, len(ids), partial=True)
    if granted < len(ids):  # this month's messages are used up: send what is left, then pause
        CampaignRecipient.objects.filter(pk__in=ids[granted:]).update(status=CampaignRecipient.Status.PENDING)
        ids = ids[:granted]
        if not ids:
            return _pause(campaign, [], limits.messages_full_text(campaign.company))
    recipients = list(CampaignRecipient.objects.filter(pk__in=ids).select_related("contact").order_by("id"))
    try:
        if campaign.channel_type == "sms":
            _send_sms(campaign, recipients)
        elif campaign.channel_type == "whatsapp":
            _send_whatsapp(campaign, recipients)
        else:
            _send_email(campaign, recipients)
    except _Stop as stop:
        # the whole channel is refusing (no balance, wrong key): stop and keep the rest waiting
        return _pause(campaign, ids, str(stop))
    except _TryLater:
        _back_to_pending(campaign, ids)
        refresh_totals(campaign)
        _queue_batch(campaign.pk, delay=60)
        return "later"
    refresh_totals(campaign)
    if CampaignRecipient.objects.filter(campaign=campaign, status=CampaignRecipient.Status.PENDING).exists():
        _queue_batch(campaign.pk, delay=max(0.0, 60 - (time.monotonic() - started)))
        return "more"
    _finish_if_done(campaign)
    return "done"


def _back_to_pending(campaign: Campaign, ids: list[int]) -> None:
    """Recipients not sent after all wait again, and their messages go back to the month."""
    from apps.billing import limits

    count = CampaignRecipient.objects.filter(pk__in=ids, status=CampaignRecipient.Status.SENDING).update(
        status=CampaignRecipient.Status.PENDING
    )
    limits.release_messages(campaign.company, count)


def _pause(campaign: Campaign, ids: list[int], problem: str) -> str:
    _back_to_pending(campaign, ids)
    Campaign.objects.filter(pk=campaign.pk, status=Campaign.Status.RUNNING).update(
        status=Campaign.Status.PAUSED, error=problem[:500], updated_at=timezone.now()
    )
    refresh_totals(campaign)
    _alert_creator(campaign, problem)
    return "paused"


class _Stop(Exception):
    pass


class _TryLater(Exception):
    pass


STOP_SMS_CODES = {"445040", "445050", "445060", "445080", "445090", "445120", "445130"}


def _mark(recipient: CampaignRecipient, status: str, *, provider_id: str = "", error: str = "") -> None:
    _mark_many([recipient], status, provider_id=provider_id, error=error)


def _mark_many(
    recipients: list[CampaignRecipient], status: str, *, provider_id: str = "", error: str = ""
) -> None:
    """One UPDATE for a whole group (a bulk SMS of 100 numbers is one row change, not 100)."""
    now = timezone.now()
    values = {"status": status, "error": error[:300]}
    if provider_id:
        values["provider_message_id"] = provider_id[:255]
    if status == CampaignRecipient.Status.SENT:
        values["sent_at"] = now
    changed = CampaignRecipient.objects.filter(pk__in=[r.pk for r in recipients]).update(
        **values, updated_at=now
    )
    if status == CampaignRecipient.Status.FAILED and changed:  # refused at once: give them back
        from apps.billing import limits
        from apps.companies.models import Company

        limits.release_messages(Company.objects.get(pk=recipients[0].company_id), changed)


def _send_sms(campaign: Campaign, recipients: list[CampaignRecipient]) -> None:
    adapter = get_adapter(campaign.channel_account)
    groups: dict[str, list[CampaignRecipient]] = {}
    if is_personal(campaign):
        for recipient in recipients:
            groups.setdefault(f"{recipient.pk}", []).append(recipient)
        texts = {key: render_text(campaign, items[0].contact, items[0]) for key, items in groups.items()}
    else:
        text = render_text(campaign, None)
        for index in range(0, len(recipients), SMS_GROUP):
            groups[str(index)] = recipients[index : index + SMS_GROUP]
        texts = dict.fromkeys(groups, text)
    for key, items in groups.items():
        try:
            provider_id = adapter.send_bulk([r.address for r in items], texts[key])
        except SendError as exc:
            if exc.code in STOP_SMS_CODES:
                raise _Stop(exc.reason) from exc
            if exc.retry:
                raise _TryLater from exc
            _mark_many(items, CampaignRecipient.Status.FAILED, error=exc.reason)
            continue
        _mark_many(items, CampaignRecipient.Status.SENT, provider_id=provider_id)


def _send_whatsapp(campaign: Campaign, recipients: list[CampaignRecipient]) -> None:
    adapter = get_adapter(campaign.channel_account)
    template = campaign.template
    failures_in_a_row = 0
    for recipient in recipients:
        try:
            provider_id = adapter.send_template(
                recipient.address,
                template.name,
                template.language,
                render_variables(campaign, recipient.contact),
            )
        except SendError as exc:
            if exc.retry:
                raise _TryLater from exc
            _mark(recipient, CampaignRecipient.Status.FAILED, error=exc.reason)
            failures_in_a_row += 1
            if failures_in_a_row >= 20:  # almost certainly the account, not the numbers
                raise _Stop(exc.reason) from exc
            continue
        failures_in_a_row = 0
        _mark(recipient, CampaignRecipient.Status.SENT, provider_id=provider_id)


def _send_email(campaign: Campaign, recipients: list[CampaignRecipient]) -> None:
    adapter = get_adapter(campaign.channel_account)
    connection = adapter.smtp_connection()
    subject = campaign.subject
    try:
        connection.open()  # one login for the whole batch
    except smtplib.SMTPAuthenticationError as exc:
        raise _Stop(_("The mail server refused the login: %(error)s") % {"error": exc}) from exc
    except (OSError, smtplib.SMTPException) as exc:
        raise _TryLater from exc
    try:
        for recipient in recipients:
            text, html = render_email(campaign, recipient.contact, recipient)
            url = unsubscribe_url(recipient)
            headers = {"List-Unsubscribe": f"<{url}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
            try:
                provider_id = adapter.send_plain(
                    recipient.address,
                    PLACEHOLDERS.sub(lambda m, c=recipient.contact: _subject_value(m, c, campaign), subject),
                    text,
                    html,
                    headers=headers,
                    connection=connection,
                )
            except SendError as exc:
                if exc.code == "auth":
                    raise _Stop(exc.reason) from exc
                if exc.retry:
                    raise _TryLater from exc
                _mark(recipient, CampaignRecipient.Status.FAILED, error=exc.reason)
                continue
            _mark(recipient, CampaignRecipient.Status.SENT, provider_id=provider_id)
    finally:
        try:
            connection.close()
        except Exception:  # noqa: BLE001 - the batch is done; a failed goodbye does not matter
            log.debug("SMTP close failed for campaign %s", campaign.pk)


def _subject_value(match, contact, campaign) -> str:
    name = contact.full_name if contact is not None else ""
    return {
        "name": name,
        "first_name": (name.split() or [""])[0],
        "company": campaign.company.name,
        "unsubscribe": "",
    }[match.group(1)]


def _finish_if_done(campaign: Campaign) -> None:
    busy = CampaignRecipient.objects.filter(
        campaign=campaign, status__in=[CampaignRecipient.Status.PENDING, CampaignRecipient.Status.SENDING]
    ).exists()
    if busy:
        return
    now = timezone.now()
    updated = Campaign.objects.filter(pk=campaign.pk, status=Campaign.Status.RUNNING).update(
        status=Campaign.Status.DONE, finished_at=now, updated_at=now
    )
    if updated:
        campaign.status = Campaign.Status.DONE
        refresh_totals(campaign)
        _alert_creator(campaign, "")


def _alert_creator(campaign: Campaign, problem: str) -> None:
    user = campaign.created_by
    if user is None or user.status != user.Status.ACTIVE:
        return
    from django.utils import translation

    from apps.notifications.services import notify

    with translation.override(user.language or campaign.company.language or settings.LANGUAGE_CODE):
        if problem:
            title = _("Campaign “%(name)s” is paused") % {"name": campaign.name}
        else:
            title = _("Campaign “%(name)s” is sent") % {"name": campaign.name}
        notify(
            user,
            title=title,
            body=problem,
            link=reverse("app:campaign_detail", args=[campaign.public_id]),
            kind="campaign",
        )


def fail_stuck(now: dt.datetime | None = None) -> int:
    """Recipients left "sending" by a worker that stopped: not sent again (it may have gone out)."""
    now = now or timezone.now()
    stuck = CampaignRecipient.objects.filter(
        status=CampaignRecipient.Status.SENDING, updated_at__lt=now - STUCK_AFTER
    )
    campaigns = set(stuck.values_list("campaign_id", flat=True)[:1000])
    count = stuck.update(
        status=CampaignRecipient.Status.FAILED,
        error=_("Not sure it was sent: the sender stopped."),
        updated_at=now,
    )
    for campaign in Campaign.objects.filter(pk__in=campaigns):
        refresh_totals(campaign)
        _finish_if_done(campaign)
    return count


# --- Test send ------------------------------------------------------------------------------------
def test_send(campaign: Campaign, address: str, *, by) -> str:
    """Send the campaign once to `address` (no recipient row, no totals). Returns "" or the error."""
    from apps.inbox.services import normalize_address

    check_ready(campaign)
    channel_type = campaign.channel_type
    address = normalize_address(channel_type, address, campaign.company)
    if not address:
        return (
            _("That is not a valid number.")
            if channel_type != "email"
            else _("That is not a valid email address.")
        )
    from apps.billing import limits

    try:
        limits.reserve_messages(campaign.company)
    except limits.LimitReached as exc:
        return exc.messages[0]
    adapter = get_adapter(campaign.channel_account)
    sample = Contact(full_name=by.full_name, company=campaign.company)
    try:
        if channel_type == "sms":
            adapter.send_bulk([address], render_text(campaign, sample))
        elif channel_type == "whatsapp":
            adapter.send_template(
                address,
                campaign.template.name,
                campaign.template.language,
                render_variables(campaign, sample),
            )
        else:
            text, html = render_email(campaign, sample, None)
            adapter.send_plain(address, f"[{_('Test')}] {campaign.subject}", text, html)
    except SendError as exc:
        limits.release_messages(campaign.company)
        return exc.reason
    return ""


# --- Delivery and replies -------------------------------------------------------------------------
def apply_provider_status(channel: ChannelAccount, provider_id: str, status: str, *, error: str = "") -> bool:
    """WhatsApp status webhooks for campaign messages (they have no inbox message)."""
    S = CampaignRecipient.Status
    order = {S.SENT: 1, S.DELIVERED: 2, S.READ: 3}
    recipient = (
        CampaignRecipient.objects.filter(provider_message_id=provider_id, campaign__channel_account=channel)
        .select_related("campaign")
        .first()
    )
    if recipient is None:
        return False
    if status == "failed":
        values = {"status": S.FAILED, "error": (error or _("Not delivered."))[:300]}
    elif status in order and order.get(status, 0) > order.get(recipient.status, 0):
        values = {"status": status}
        if status in (S.DELIVERED, S.READ) and recipient.delivered_at is None:
            values["delivered_at"] = timezone.now()
    else:
        return True
    CampaignRecipient.objects.filter(pk=recipient.pk).update(**values, updated_at=timezone.now())
    refresh_totals(recipient.campaign)
    return True


def poll_sms_reports(now: dt.datetime | None = None) -> int:
    """Delivery reports of campaign SMS sent in the last 2 days (the "campaign-sms-reports" job)."""
    now = now or timezone.now()
    rows = (
        CampaignRecipient.objects.filter(
            status=CampaignRecipient.Status.SENT,
            campaign__channel_account__type="sms",
            sent_at__gte=now - dt.timedelta(days=REPORT_DAYS),
        )
        .exclude(provider_message_id="")
        .values_list("provider_message_id", "campaign_id")
        .distinct()[:200]
    )
    updated = 0
    touched = set()
    for provider_id, campaign_id in rows:
        campaign = Campaign.objects.select_related("channel_account").get(pk=campaign_id)
        items = list(
            CampaignRecipient.objects.filter(
                campaign_id=campaign_id, provider_message_id=provider_id, status=CampaignRecipient.Status.SENT
            )
        )
        try:
            report = get_adapter(campaign.channel_account).report_many(
                provider_id, [r.address for r in items]
            )
        except Exception:  # noqa: BLE001 - the next run tries again
            log.warning("SMS report failed for campaign %s / %s", campaign_id, provider_id)
            continue
        from apps.channels.adapters.sms import gateway_number

        delivered, failed = [], {}
        for recipient in items:
            result = report.get(gateway_number(recipient.address))
            if result == "delivered":
                delivered.append(recipient.pk)
            elif result:
                failed.setdefault(result.partition(":")[2][:300], []).append(recipient.pk)
        if delivered:
            CampaignRecipient.objects.filter(pk__in=delivered).update(
                status=CampaignRecipient.Status.DELIVERED, delivered_at=now, updated_at=now
            )
        for error, pks in failed.items():
            CampaignRecipient.objects.filter(pk__in=pks).update(
                status=CampaignRecipient.Status.FAILED, error=error, updated_at=now
            )
        updated += len(delivered) + sum(len(pks) for pks in failed.values())
        touched.add(campaign_id)
    for campaign in Campaign.objects.filter(pk__in=touched):
        refresh_totals(campaign)
    return updated


def note_reply(conversation, message) -> CampaignRecipient | None:
    """A customer wrote: if a campaign reached them on this channel lately, it counts as a reply
    (and the conversation shows which campaign they answer)."""
    channel = conversation.channel_account
    since = timezone.now() - REPLY_WINDOW
    recipient = (
        CampaignRecipient.objects.filter(
            contact_id=conversation.contact_id,
            campaign__channel_account=channel,
            sent_at__gte=since,
            replied_at__isnull=True,
        )
        .select_related("campaign")
        .order_by("-sent_at")
        .first()
    )
    if recipient is None:
        return None
    now = timezone.now()
    if not CampaignRecipient.objects.filter(pk=recipient.pk, replied_at__isnull=True).update(replied_at=now):
        return None
    Campaign.objects.filter(pk=recipient.campaign_id).update(replied_count=F("replied_count") + 1)
    from apps.inbox.models import ConversationEvent
    from apps.inbox.services import add_event

    add_event(
        conversation,
        ConversationEvent.Kind.CAMPAIGN,
        campaign=str(recipient.campaign.public_id),
        name=recipient.campaign.name,
    )
    campaigns_changed(recipient.campaign)
    return recipient


# --- Opt-out --------------------------------------------------------------------------------------
def opt_out(
    contact: Contact, channel_type: str, *, reason: str, campaign=None, address: str = "", by=None
) -> bool:
    """The contact gets no more campaigns of this kind of channel. False if they already said so."""
    try:
        with transaction.atomic():
            OptOut.objects.create(
                company_id=contact.company_id,
                contact=contact,
                channel_type=channel_type,
                address=address[:255],
                reason=reason,
                campaign=campaign,
                by=by,
            )
    except IntegrityError:
        return False
    current = list(contact.opted_out or [])
    if channel_type not in current:
        Contact.objects.filter(pk=contact.pk).update(opted_out=[*current, channel_type])
        contact.opted_out = [*current, channel_type]
    from apps.crm.services import contacts_changed, system_event

    system_event(
        contact.company, contact=contact, user=by, event="opted_out", channel=channel_type, reason=reason
    )
    contacts_changed(contact.company_id, [contact], what="opt_out")
    return True


def opt_in(contact: Contact, channel_type: str, *, by=None) -> bool:
    deleted, _rows = OptOut.objects.filter(contact=contact, channel_type=channel_type).delete()
    current = [c for c in (contact.opted_out or []) if c != channel_type]
    if current != list(contact.opted_out or []) or deleted:
        Contact.objects.filter(pk=contact.pk).update(opted_out=current)
        contact.opted_out = current
        from apps.crm.services import contacts_changed, system_event

        system_event(contact.company, contact=contact, user=by, event="opted_in", channel=channel_type)
        contacts_changed(contact.company_id, [contact], what="opt_in")
        return True
    return False


def keyword(text: str) -> str:
    """ "stop" / "start" when the whole message is such a word, else ""."""
    word = " ".join((text or "").split()).strip(" .!").upper()
    if word in STOP_WORDS or word.lower() in STOP_WORDS:
        return "stop"
    if word in START_WORDS or word.lower() in START_WORDS:
        return "start"
    return ""


def handle_keyword(conversation, message) -> str:
    """STOP / START from a customer. Returns what was done ("stop", "start" or "")."""
    found = keyword(message.body)
    if not found:
        return ""
    contact = conversation.contact
    channel_type = conversation.channel_account.type
    from apps.inbox.models import ConversationEvent
    from apps.inbox.services import add_event

    if found == "stop":
        recipient = (
            CampaignRecipient.objects.filter(
                contact=contact, campaign__channel_account=conversation.channel_account
            )
            .order_by("-sent_at")
            .first()
        )
        changed = opt_out(
            contact,
            channel_type,
            reason=OptOut.Reason.KEYWORD,
            campaign=recipient.campaign if recipient else None,
            address=conversation.identity.external_id if conversation.identity else "",
        )
        if changed and recipient is not None:
            CampaignRecipient.objects.filter(pk=recipient.pk).update(opted_out_at=timezone.now())
            refresh_totals(recipient.campaign)
        add_event(conversation, ConversationEvent.Kind.OPT_OUT, channel=channel_type, stop=True)
    else:
        opt_in(contact, channel_type)
        add_event(conversation, ConversationEvent.Kind.OPT_OUT, channel=channel_type, stop=False)
    return found


def unsubscribe(recipient: CampaignRecipient) -> bool:
    campaign = recipient.campaign
    if recipient.contact is None:
        return False
    changed = opt_out(
        recipient.contact,
        campaign.channel_type,
        reason=OptOut.Reason.LINK,
        campaign=campaign,
        address=recipient.address,
    )
    if recipient.opted_out_at is None:
        CampaignRecipient.objects.filter(pk=recipient.pk).update(opted_out_at=timezone.now())
        refresh_totals(campaign)
    return changed
