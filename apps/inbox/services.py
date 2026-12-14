"""Inbox work: receiving and sending messages, assigning, statuses, and the real-time events.

Views and background jobs call these; they check permissions themselves before calling.

Real-time events (all sent after the database commit):
    company  inbox.conversation  {id, what}                 a conversation changed (lists reload)
    company  inbox.message       {conversation, message}    a new message (open threads fetch it)
    company  inbox.status        {conversation, message, status, error}   ticks
    company  inbox.typing        {conversation, user_id, name, visitor}   someone is typing
    user     inbox.alert         {conversation, name, preview, channel}   sound / desktop pop-up
Events carry ids only (no message text) except inbox.alert, which goes only to people who may see
the conversation; pages load the text through views that check permissions.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Iterable

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, QuerySet
from django.http import Http404
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.channels.adapters import get_adapter
from apps.channels.adapters.base import InboundMessage, StatusUpdate
from apps.channels.models import ChannelAccount
from apps.core import filetypes
from apps.core.presence import get_presence, scope_key
from apps.core.realtime import push_to_company, push_to_users
from apps.crm.models import Contact, ContactIdentity
from apps.crm.services import company_region, contacts_changed, normalize_email, normalize_phone, system_event
from apps.notifications.services import notify
from apps.rbac.models import Team

from .models import Attachment, Conversation, ConversationEvent, Message

log = logging.getLogger(__name__)

# A contact created by a channel message gets the matching source (the values are the same).
IDENTITY_TO_SOURCE = {value: value for value in Contact.Source.values}
CHANNEL_TO_IDENTITY = {
    "webchat": "website_chat",
    "sms": "sms",
    "email": "email",
    "whatsapp": "whatsapp",
    "messenger": "messenger",
    "instagram": "instagram",
    "telegram": "telegram",
}


# --- Who sees what --------------------------------------------------------------------------------
def users_with_perm(company_id: int, code: str) -> QuerySet:
    return (
        User.objects.filter(company_id=company_id, level=User.Level.COMPANY, status=User.Status.ACTIVE)
        .filter(Q(is_owner=True) | Q(role__company_id=company_id, role__permissions__code=code))
        .distinct()
    )


def team_ids(user) -> list[int]:
    if not hasattr(user, "_inbox_team_ids"):
        user._inbox_team_ids = list(user.teams.values_list("pk", flat=True))
    return user._inbox_team_ids


def visibility_q(user) -> Q | None:
    """None = everything; otherwise the filter of conversations the user may see."""
    if user.can("inbox.view_all"):
        return None
    teams = team_ids(user)
    mine = Q(assigned_to=user)
    unassigned_for_me = Q(assigned_to__isnull=True) & (Q(team__isnull=True) | Q(team__in=teams))
    if user.can("inbox.view_team"):
        return mine | Q(team__in=teams) | unassigned_for_me
    if user.can("inbox.view_assigned"):
        return mine | unassigned_for_me
    return Q(pk__in=[])


def visible_conversations(user, company) -> QuerySet:
    qs = Conversation.objects.for_company(company)
    q = visibility_q(user)
    return qs if q is None else qs.filter(q)


def can_see(user, conversation: Conversation) -> bool:
    if conversation.company_id != user.company_id:
        return False
    return visible_conversations(user, user.company).filter(pk=conversation.pk).exists()


def get_visible_or_404(user, company, public_id) -> Conversation:
    found = (
        visible_conversations(user, company)
        .select_related("contact", "channel_account", "assigned_to", "team", "visitor", "identity")
        .filter(public_id=public_id)
        .first()
    )
    if found is None:
        raise Http404
    return found


VIEW_CODES = ("inbox.view_all", "inbox.view_team", "inbox.view_assigned")


def users_who_see(conversation: Conversation) -> list[int]:
    """Ids of active users who may see this conversation (for alerts).

    The same rules as visibility_q, decided in Python from three queries whatever the number of
    people: this runs for every incoming message, so it must not cost a query per agent."""
    from apps.rbac.models import Role

    people = list(
        users_with_perm(conversation.company_id, "inbox.view_assigned").values_list(
            "pk", "is_owner", "role_id"
        )
    )
    if not people:
        return []
    role_codes: dict[int, set[str]] = {}
    for role_id, code in Role.permissions.through.objects.filter(
        role_id__in={role for _pk, _owner, role in people if role}, permission__code__in=VIEW_CODES
    ).values_list("role_id", "permission__code"):
        role_codes.setdefault(role_id, set()).add(code)
    teams: dict[int, set[int]] = {}
    for user_id, team_id in User.teams.through.objects.filter(
        user_id__in=[pk for pk, _owner, _role in people]
    ).values_list("user_id", "team_id"):
        teams.setdefault(user_id, set()).add(team_id)

    assigned, team = conversation.assigned_to_id, conversation.team_id
    result = []
    for pk, is_owner, role_id in people:
        codes = set(VIEW_CODES) if is_owner else role_codes.get(role_id, set())
        mine = teams.get(pk, set())
        unassigned_for_me = assigned is None and (team is None or team in mine)
        if (
            "inbox.view_all" in codes
            or assigned == pk
            or ("inbox.view_team" in codes and team in mine)
            or (codes & {"inbox.view_team", "inbox.view_assigned"} and unassigned_for_me)
        ):
            result.append(pk)
    return result


# --- Real-time events -----------------------------------------------------------------------------
def conversation_changed(conversation: Conversation, what: str = "") -> None:
    push_to_company(
        conversation.company_id,
        "inbox.conversation",
        {"id": str(conversation.public_id), "what": what, "status": conversation.status},
    )
    from apps.api import events

    events.conversation_changed(conversation, what)


def message_added(message: Message) -> None:
    push_to_company(
        message.company_id,
        "inbox.message",
        {
            "conversation": str(message.conversation.public_id),
            "message": str(message.public_id),
            "direction": message.direction,
            "note": message.is_note,
        },
    )
    from apps.api import events

    events.message_added(message)


def message_status_changed(message: Message) -> None:
    push_to_company(
        message.company_id,
        "inbox.status",
        {
            "conversation": str(message.conversation.public_id),
            "message": str(message.public_id),
            "status": message.status,
            "error": message.error,
        },
    )
    from apps.api import events

    events.message_status_changed(message)


def message_removed(conversation: Conversation, message_public_id) -> None:
    push_to_company(
        conversation.company_id,
        "inbox.removed",
        {"conversation": str(conversation.public_id), "message": str(message_public_id)},
    )


def send_alerts(conversation: Conversation, message: Message) -> None:
    """A beep and (when the tab is hidden) a desktop pop-up for whoever should answer."""
    targets = [conversation.assigned_to_id] if conversation.assigned_to_id else users_who_see(conversation)
    data = {
        "conversation": str(conversation.public_id),
        "name": conversation.contact.full_name,
        "preview": message.preview[:120],
        "channel": conversation.channel_account.type,
        "assigned": bool(conversation.assigned_to_id),
    }
    push_to_users(targets, "inbox.alert", data)


# --- Contacts from channel identities -------------------------------------------------------------
def find_or_create_identity(channel: ChannelAccount, inbound: InboundMessage) -> ContactIdentity:
    company = channel.company
    identity = (
        ContactIdentity.objects.select_related("contact")
        .filter(company=company, channel_type=inbound.identity_type, external_id=inbound.external_user_id)
        .first()
    )
    if identity is not None:
        contact = identity.contact
        while contact.merged_into_id:  # merged contacts hand their identities over, but be safe
            contact = contact.merged_into
        if contact.deleted_at is None:
            if contact.pk != identity.contact_id:
                ContactIdentity.objects.filter(pk=identity.pk).update(contact=contact)
                identity.contact = contact
            if inbound.name and not identity.display_name:
                ContactIdentity.objects.filter(pk=identity.pk).update(display_name=inbound.name[:150])
            return identity
        # The contact was deleted: the customer writing again starts a fresh contact.
        identity.delete()
    contact = (
        find_contact(company, phone=inbound.phone, email=inbound.email) if inbound.match_contact else None
    )
    created = False
    if contact is None:
        name = inbound.name or inbound.phone or inbound.email or _("Customer")
        contact = Contact.objects.create(
            company=company,
            full_name=name[:150],
            mobile=inbound.phone if inbound.phone.startswith("+") else "",
            email=inbound.email,
            source=IDENTITY_TO_SOURCE.get(inbound.identity_type, "manual"),
        )
        created = True
    try:
        with transaction.atomic():
            identity = ContactIdentity.objects.create(
                company=company,
                contact=contact,
                channel_type=inbound.identity_type,
                external_id=inbound.external_user_id[:255],
                display_name=inbound.name[:150],
            )
    except IntegrityError:  # the same customer's other message won the race
        identity = ContactIdentity.objects.select_related("contact").get(
            company=company, channel_type=inbound.identity_type, external_id=inbound.external_user_id
        )
        if created:
            contact.delete()
        return identity
    if created:
        system_event(company, contact=contact, event="contact_created", channel=channel.type)
        contacts_changed(company.pk, [contact], what="created")
        from apps.automation import engine

        engine.run("contact_created", company, contact=contact)
        from apps.api import events

        events.contact_created(contact)
    return identity


def find_contact(company, *, phone: str = "", email: str = "") -> Contact | None:
    alive = Contact.objects.for_company(company).filter(deleted_at__isnull=True)
    if phone:
        found = alive.filter(mobile=phone).order_by("created_at").first()
        if found:
            return found
    if email:
        found = alive.filter(email__iexact=email).order_by("created_at").first()
        if found:
            return found
    return None


def identity_for_contact(channel: ChannelAccount, contact: Contact) -> ContactIdentity:
    """The identity an agent writes to when starting a conversation (SMS / WhatsApp: mobile; email)."""
    identity_type = CHANNEL_TO_IDENTITY[channel.type]
    existing = contact.identities.filter(channel_type=identity_type).first()
    if existing:
        return existing
    if channel.type in ("sms", "whatsapp"):
        external = contact.mobile
    elif channel.type == "email":
        external = contact.email
    else:
        external = ""
    if not external:
        raise ValueError("no address")
    identity, _created = ContactIdentity.objects.get_or_create(
        company=contact.company,
        channel_type=identity_type,
        external_id=external,
        defaults={"contact": contact, "display_name": contact.full_name},
    )
    return identity


# --- Conversations --------------------------------------------------------------------------------
def add_event(conversation: Conversation, kind: str, *, user=None, **data) -> ConversationEvent:
    return ConversationEvent.objects.create(
        company_id=conversation.company_id, conversation=conversation, kind=kind, user=user, data=data
    )


def open_conversation_for(
    channel: ChannelAccount,
    contact: Contact,
    identity: ContactIdentity | None,
    *,
    subject: str = "",
    thread_refs: Iterable[str] = (),
    visitor=None,
    reopen: bool = True,
) -> tuple[Conversation, bool]:
    """The open conversation of this contact on this channel; a recently resolved one reopened
    (within the company's reopen hours), or a new one. Returns (conversation, is_new)."""
    company = channel.company
    base = Conversation.objects.filter(
        company=company, contact=contact, channel_account=channel, visitor=visitor
    )
    found = base.select_for_update().exclude(status=Conversation.Status.RESOLVED).first()
    if found:
        return found, False
    candidate = None
    refs = [r for r in thread_refs if r]
    if refs:  # an email reply belongs to the conversation it answers
        hit = (
            Message.objects.filter(channel_account=channel, provider_message_id__in=refs)
            .select_related("conversation")
            .order_by("-id")
            .first()
        )
        if hit and hit.conversation.contact_id == contact.pk:
            candidate = hit.conversation
    if candidate is None and reopen:
        hours = getattr(getattr(company, "settings", None), "reopen_hours", 24)
        candidate = (
            base.filter(resolved_at__gte=timezone.now() - dt.timedelta(hours=hours))
            .order_by("-resolved_at")
            .first()
        )
    if candidate is not None:
        candidate = Conversation.objects.select_for_update().get(pk=candidate.pk)
        candidate.status = Conversation.Status.OPEN
        candidate.resolved_at = None
        candidate.snoozed_until = None
        candidate.save(update_fields=["status", "resolved_at", "snoozed_until", "updated_at"])
        add_event(candidate, ConversationEvent.Kind.STATUS, status="open", reopened=True)
        return candidate, False
    try:
        with transaction.atomic():
            conversation = Conversation.objects.create(
                company=company,
                contact=contact,
                identity=identity,
                channel_account=channel,
                visitor=visitor,
                team=channel.default_team,
                subject=subject[:255],
            )
    except IntegrityError:  # opened by a parallel message a moment ago
        return base.select_for_update().exclude(status=Conversation.Status.RESOLVED).get(), False
    add_event(conversation, ConversationEvent.Kind.CREATED, channel=channel.type)
    from apps.api import events

    events.conversation_created(conversation)
    return conversation, True


def receive(channel: ChannelAccount, inbound: InboundMessage, *, visitor=None) -> Message | None:
    """Save one message from a customer (or an echo of one the business sent elsewhere).
    Returns None when it was already saved (providers repeat webhooks)."""
    if (
        inbound.provider_message_id
        and Message.objects.filter(
            channel_account=channel, provider_message_id=inbound.provider_message_id
        ).exists()
    ):
        return None
    with transaction.atomic():
        identity = find_or_create_identity(channel, inbound)
        contact = identity.contact
        conversation, is_new = open_conversation_for(
            channel,
            contact,
            identity,
            subject=inbound.subject,
            thread_refs=inbound.thread_refs,
            visitor=visitor,
            reopen=not inbound.echo,
        )
        now = timezone.now()
        at = min(inbound.timestamp or now, now)
        try:
            with transaction.atomic():
                message = Message.objects.create(
                    company_id=channel.company_id,
                    conversation=conversation,
                    channel_account=channel,
                    direction=Message.Direction.OUT if inbound.echo else Message.Direction.IN,
                    sender_type=Message.Sender.SYSTEM if inbound.echo else Message.Sender.CONTACT,
                    kind=inbound.kind if inbound.kind in Message.Kind.values else Message.Kind.TEXT,
                    body=inbound.body,
                    html=inbound.html,
                    payload=inbound.payload,
                    provider_message_id=inbound.provider_message_id[:255],
                    status=Message.Status.SENT if inbound.echo else Message.Status.RECEIVED,
                    sent_at=at if inbound.echo else None,
                )
        except IntegrityError:
            return None
        for item in inbound.attachments:
            if item.content is not None:  # what the file is, from its bytes (not the provider's label)
                item.mime_type = filetypes.of_bytes(item.content, item.name)
            attachment = Attachment(
                company_id=channel.company_id,
                message=message,
                mime_type=item.mime_type[:100],
                original_name=item.name[:255],
                external_ref=item.external_ref[:500],
                size=len(item.content or b""),
            )
            if item.content is not None:
                attachment.file.save(item.name or "file", ContentFile(item.content), save=False)
            attachment.save()
            if item.content is None and item.external_ref:
                from apps.channels.tasks import download_attachment

                transaction.on_commit(lambda pk=attachment.pk: download_attachment.delay(pk))
        updates = ["last_message_at", "last_message_preview", "last_message_direction", "updated_at"]
        conversation.last_message_at = now
        conversation.last_message_preview = message.preview
        conversation.last_message_direction = message.direction
        if identity and conversation.identity_id is None:
            conversation.identity = identity
            updates.append("identity")
        if inbound.subject and not conversation.subject:
            conversation.subject = inbound.subject[:255]
            updates.append("subject")
        if not inbound.echo:
            conversation.last_inbound_at = now
            conversation.unread_count += 1
            if conversation.waiting_since is None:
                conversation.waiting_since = now
            updates += ["last_inbound_at", "unread_count", "waiting_since"]
            if conversation.status in (Conversation.Status.SNOOZED, Conversation.Status.PENDING):
                conversation.status = Conversation.Status.OPEN
                conversation.snoozed_until = None
                updates += ["status", "snoozed_until"]
                add_event(conversation, ConversationEvent.Kind.STATUS, status="open", by_customer=True)
        conversation.save(update_fields=list(dict.fromkeys(updates)))
        Contact.objects.filter(pk=contact.pk).update(last_contacted_at=now)
        if not inbound.echo:
            after_customer_message(conversation, message, inbound, is_new=is_new)
    message_added(message)
    conversation_changed(conversation, "new" if is_new else "message")
    if not inbound.echo:
        send_alerts(conversation, message)
    return message


def after_customer_message(
    conversation: Conversation, message: Message, inbound: InboundMessage, *, is_new: bool
):
    """What happens after a customer's message is saved, in this order (plan 6.3):
    STOP / START keyword -> campaign reply -> menu bot -> automation rules -> auto-assign ->
    welcome or away reply."""
    from apps.automation import bot, engine
    from apps.campaigns import services as campaigns

    word = campaigns.handle_keyword(conversation, message)
    campaigns.note_reply(conversation, message)
    waiting_for_choice = False if word else bot.handle(conversation, message, is_new=is_new)
    if is_new:
        engine.run("conversation_created", conversation.company, conversation=conversation, message=message)
    engine.run("message_received", conversation.company, conversation=conversation, message=message)
    conversation.refresh_from_db(fields=["assigned_to", "team", "status", "bot_state"])
    if conversation.assigned_to_id is None and not waiting_for_choice:
        auto_assign(conversation)
    if word:
        return
    if is_new and not waiting_for_choice:
        maybe_send_welcome_message(conversation, inbound)
    maybe_send_away_message(conversation, inbound)


def maybe_send_welcome_message(conversation: Conversation, inbound: InboundMessage) -> None:
    """Inside business hours, the first message of a new conversation gets the welcome message."""
    company_settings = getattr(conversation.company, "settings", None)
    text = (company_settings.welcome_message or "").strip() if company_settings else ""
    if not text or conversation.channel_account.type == "email" or not is_open_now(conversation.company):
        return
    send_bot_message(conversation, text, payload={"welcome": True})


def apply_status(channel: ChannelAccount, update: StatusUpdate) -> int:
    """Move sent messages forward (sent -> delivered -> read) or mark them failed. Returns how many
    changed. A provider id starting with "*" means "every message to this customer up to then"."""
    if update.status not in ("sent", "delivered", "read", "failed"):
        return 0
    if update.provider_message_id.startswith("*"):
        customer = update.provider_message_id[1:]
        messages = Message.objects.filter(
            channel_account=channel,
            direction=Message.Direction.OUT,
            conversation__identity__external_id=customer,
            status__in=["sent", "delivered"],
        ).exclude(kind=Message.Kind.NOTE)
        if update.timestamp:
            messages = messages.filter(created_at__lte=update.timestamp + dt.timedelta(seconds=2))
        messages = list(messages.select_related("conversation")[:200])
    else:
        messages = list(
            Message.objects.filter(channel_account=channel)
            .filter(
                Q(provider_message_id=update.provider_message_id)
                | Q(payload__extra_ids__contains=[update.provider_message_id])
            )
            .select_related("conversation")
        )
    changed = 0
    for message in messages:
        if set_message_status(message, update.status, error=update.error, at=update.timestamp):
            changed += 1
    if not messages and not update.provider_message_id.startswith("*"):
        from apps.campaigns.services import apply_provider_status

        changed += int(
            apply_provider_status(channel, update.provider_message_id, update.status, error=update.error)
        )
    return changed


def set_message_status(message: Message, status: str, *, error: str = "", at=None) -> bool:
    order = Message.STATUS_ORDER
    current = message.status
    if status == "failed":
        if current in ("delivered", "read", "failed"):
            return False
    elif current == "failed" or order.get(status, -1) <= order.get(current, -1):
        return False
    at = at or timezone.now()
    if status == "failed" and current == Message.Status.QUEUED and message.sender_type in COUNTED_SENDERS:
        from apps.billing import limits

        limits.release_messages(message.company, 1, at=message.created_at)  # it never left
    message.status = status
    fields = ["status", "updated_at"]
    if status == "failed":
        message.error = (error or _("The provider could not deliver it."))[:500]
        fields.append("error")
    if status in ("sent", "delivered", "read") and not message.sent_at:
        message.sent_at = at
        fields.append("sent_at")
    if status in ("delivered", "read") and not message.delivered_at:
        message.delivered_at = at
        fields.append("delivered_at")
    if status == "read":
        message.read_at = at
        fields.append("read_at")
    message.save(update_fields=fields)
    message_status_changed(message)
    return True


# --- Sending --------------------------------------------------------------------------------------
class SendRefused(Exception):
    """The message cannot be sent (window closed, channel off, ...). Text is for the agent."""


class LimitRefused(SendRefused):
    """A plan limit stops it (messages this month, storage)."""


# these take from the monthly allowance
COUNTED_SENDERS = (Message.Sender.USER, Message.Sender.BOT, Message.Sender.API)


def channel_in_plan(channel: ChannelAccount) -> bool:
    from apps.channels.services import FEATURE_FOR_TYPE

    feature = FEATURE_FOR_TYPE.get(channel.type)
    return feature is None or channel.company.has_feature(feature)


def _take_message(company) -> None:
    """One message from this month's allowance, or SendRefused with the "upgrade" text."""
    from apps.billing import limits

    try:
        limits.reserve_messages(company)
    except limits.LimitReached as exc:
        raise LimitRefused(exc.messages[0]) from exc


def _may_send_automatic(conversation: Conversation) -> bool:
    """For welcome, away, bot and automation messages: quietly skipped when the plan does not allow it."""
    from apps.billing import limits

    if not channel_in_plan(conversation.channel_account):
        return False
    try:
        limits.reserve_messages(conversation.company)
    except limits.LimitReached:
        return False
    return True


def check_can_send(conversation: Conversation, *, template: bool = False) -> None:
    channel = conversation.channel_account
    if channel.status == ChannelAccount.Status.DISABLED:
        raise SendRefused(_("This channel is turned off."))
    if not channel_in_plan(channel):
        from apps.billing import limits

        raise SendRefused(
            limits.with_hint(
                _("%(channel)s is not part of your plan, so replies cannot be sent here.")
                % {"channel": channel.get_type_display()}
            )
        )
    adapter = get_adapter(channel)
    if not template and not adapter.can_send_free_text(conversation):
        raise SendRefused(adapter.window_text())
    if channel.type == "webchat" and conversation.visitor_id is None:
        raise SendRefused(_("This conversation has no website visitor."))


def send_message(
    conversation: Conversation,
    *,
    user,
    body: str,
    files: Iterable = (),
    client_id: str = "",
    template: dict | None = None,
    api_key=None,
) -> Message:
    """Save an agent's reply as "sending" and hand it to the outbound queue.

    api_key: sent through the public API with this key (no person; user is None)."""
    check_can_send(conversation, template=bool(template))
    files = list(files)
    if files:
        from apps.billing import limits

        try:
            limits.check_storage(conversation.company, sum(getattr(f, "size", 0) or 0 for f in files))
        except limits.LimitReached as exc:
            raise LimitRefused(exc.messages[0]) from exc
    if client_id:
        existing = Message.objects.filter(conversation=conversation, client_id=client_id).first()
        if existing:
            return existing
    with transaction.atomic():
        conversation = Conversation.objects.select_for_update().get(pk=conversation.pk)
        kind = Message.Kind.TEMPLATE if template else Message.Kind.TEXT
        if conversation.channel_account.type == "email":
            kind = Message.Kind.EMAIL
        elif files and not body:
            from apps.channels.adapters.base import kind_for_mime

            kind = (
                kind_for_mime(getattr(files[0], "content_type", "")) if len(files) == 1 else Message.Kind.FILE
            )
        payload = {"template": template} if template else {}
        if api_key is not None:
            payload["api_key"] = api_key.name
        try:
            with transaction.atomic():
                _take_message(conversation.company)  # undone with the rest if this fails
                message = Message.objects.create(
                    company_id=conversation.company_id,
                    conversation=conversation,
                    channel_account=conversation.channel_account,
                    direction=Message.Direction.OUT,
                    sender_type=Message.Sender.API if api_key is not None else Message.Sender.USER,
                    sender_user=user,
                    kind=kind,
                    body=body,
                    payload=payload,
                    client_id=client_id[:64],
                    status=Message.Status.QUEUED,
                )
        except IntegrityError:
            return Message.objects.get(conversation=conversation, client_id=client_id)
        for upload in files:
            Attachment.objects.create(
                company_id=conversation.company_id,
                message=message,
                file=upload,
                mime_type=(getattr(upload, "content_type", "") or "application/octet-stream")[:100],
                size=upload.size,
                original_name=upload.name[:255],
            )
        now = timezone.now()
        conversation.last_message_at = now
        conversation.last_message_preview = message.preview
        conversation.last_message_direction = message.direction
        conversation.waiting_since = None
        conversation.unread_count = 0
        fields = [
            "last_message_at",
            "last_message_preview",
            "last_message_direction",
            "waiting_since",
            "unread_count",
            "updated_at",
        ]
        if conversation.first_response_at is None and conversation.last_inbound_at is not None:
            conversation.first_response_at = now
            fields.append("first_response_at")
        if conversation.status != Conversation.Status.OPEN:
            add_event(conversation, ConversationEvent.Kind.STATUS, user=user, status="open", by_reply=True)
            conversation.status = Conversation.Status.OPEN
            conversation.resolved_at = None
            conversation.snoozed_until = None
            fields += ["status", "resolved_at", "snoozed_until"]
        if conversation.assigned_to_id is None and user is not None:
            conversation.assigned_to = user  # whoever answers an unassigned conversation takes it
            fields.append("assigned_to")
            add_event(
                conversation, ConversationEvent.Kind.ASSIGNED, user=user, to=user.pk, name=user.full_name
            )
        conversation.save(update_fields=fields)
        from .tasks import deliver_message

        transaction.on_commit(lambda: deliver_message.delay(message.pk))
        if user is not None:
            from apps.tickets.services import agent_replied

            agent_replied(conversation, at=now)
    message.conversation = conversation
    message_added(message)
    conversation_changed(conversation, "reply")
    return message


def deliver(message_id: int, *, last_try: bool = True) -> str:
    """Send a queued message through its channel. Returns the new status. Raises RetryLater when
    the provider asked to try again and this is not the last try."""
    message = (
        Message.objects.select_related(
            "conversation__identity", "conversation__contact", "channel_account", "sender_user"
        )
        .filter(pk=message_id)
        .first()
    )
    if message is None or message.status != Message.Status.QUEUED:
        return message.status if message else "missing"
    from apps.channels.adapters.base import SendError

    adapter = get_adapter(message.channel_account)
    try:
        result = adapter.send(message)
    except SendError as exc:
        if exc.retry and not last_try:
            raise RetryLater(exc.reason) from exc
        message.error = exc.reason
        message.status = Message.Status.FAILED
        message.save(update_fields=["status", "error", "updated_at"])
        message_status_changed(message)
        return message.status
    if result.payload:
        message.payload = {**(message.payload or {}), **result.payload}
    message.status = result.status
    message.sent_at = timezone.now()
    message.error = ""
    fields = ["provider_message_id", "payload", "status", "sent_at", "error", "updated_at"]
    message.provider_message_id = result.provider_message_id[:255]
    for _attempt in range(3):
        _make_room_for_provider_id(message)
        try:
            with transaction.atomic():
                message.save(update_fields=fields)
            break
        except IntegrityError:  # an echo was saved between the check and the save: look again
            continue
    else:
        message.provider_message_id = ""
        message.save(update_fields=fields)
    message_status_changed(message)
    return message.status


def _make_room_for_provider_id(message: Message) -> None:
    """The provider's id for a reply we just sent may already be on another row. Meta sends an
    "echo" of every reply, and it can arrive before the send call returns: that echo is this same
    reply, so it goes away (and off the agents' screens). Any other clash keeps our reply without
    the id rather than leaving it stuck as "Sending"."""
    if not message.provider_message_id:
        return
    twin = (
        Message.objects.filter(
            channel_account_id=message.channel_account_id, provider_message_id=message.provider_message_id
        )
        .exclude(pk=message.pk)
        .first()
    )
    if twin is None:
        return
    is_echo = (
        twin.conversation_id == message.conversation_id
        and twin.direction == Message.Direction.OUT
        and twin.sender_type == Message.Sender.SYSTEM
    )
    if is_echo:
        removed = twin.public_id
        twin.delete()
        message_removed(message.conversation, removed)
    else:
        log.warning(
            "Channel %s gave id %s to two messages (%s, %s); the newer one keeps no provider id.",
            message.channel_account_id,
            message.provider_message_id,
            twin.pk,
            message.pk,
        )
        message.provider_message_id = ""


class RetryLater(Exception):
    pass


MENTION = re.compile(r"@([^\s@][^@\n]{0,60})")


def add_note(conversation: Conversation, *, user, body: str, mentions: Iterable = ()) -> Message:
    """An internal note only colleagues see. Mentioned colleagues are notified."""
    now = timezone.now()
    with transaction.atomic():
        message = Message.objects.create(
            company_id=conversation.company_id,
            conversation=conversation,
            channel_account=conversation.channel_account,
            direction=Message.Direction.OUT,
            sender_type=Message.Sender.USER,
            sender_user=user,
            kind=Message.Kind.NOTE,
            body=body,
            status=Message.Status.SENT,
            sent_at=now,
            payload={"mentions": [str(m.public_id) for m in mentions]},
        )
        Conversation.objects.filter(pk=conversation.pk).update(updated_at=now)
    link = conversation_url(conversation)
    for person in mentions:
        if person.pk != user.pk:
            notify(
                person,
                title=_("%(name)s mentioned you") % {"name": user.full_name},
                body=f"{conversation.contact.full_name}: {body[:140]}",
                link=link,
                kind="mention",
            )
    message_added(message)
    return message


def conversation_url(conversation: Conversation) -> str:
    from django.urls import reverse

    return reverse("app:inbox_conversation", args=[conversation.public_id])


def start_conversation(
    channel: ChannelAccount,
    contact: Contact,
    *,
    user,
    body: str = "",
    subject: str = "",
    template: dict | None = None,
    files: Iterable = (),
    client_id: str = "",
    api_key=None,
) -> tuple[Conversation, Message]:
    """An agent (or the API, with user=None) writes first (SMS, email, WhatsApp template).
    Returns the conversation and the message."""
    identity = identity_for_contact(channel, contact)
    with transaction.atomic():
        conversation, is_new = open_conversation_for(
            channel, contact, identity, subject=subject, reopen=False
        )
        if subject and not conversation.subject:
            conversation.subject = subject[:255]
            conversation.save(update_fields=["subject", "updated_at"])
        if is_new and user is not None:
            conversation.assigned_to = user
            conversation.save(update_fields=["assigned_to", "updated_at"])
            add_event(
                conversation, ConversationEvent.Kind.ASSIGNED, user=user, to=user.pk, name=user.full_name
            )
    message = send_message(
        conversation,
        user=user,
        body=body,
        template=template,
        files=files,
        client_id=client_id,
        api_key=api_key,
    )
    return conversation, message


# --- Actions --------------------------------------------------------------------------------------
def assign(conversation: Conversation, to_user, *, by) -> bool:
    if conversation.assigned_to_id == (to_user.pk if to_user else None):
        return False
    conversation.assigned_to = to_user
    conversation.unassigned_alerted_at = None
    conversation.save(update_fields=["assigned_to", "unassigned_alerted_at", "updated_at"])
    add_event(
        conversation,
        ConversationEvent.Kind.ASSIGNED,
        user=by,
        to=to_user.pk if to_user else None,
        name=to_user.full_name if to_user else "",
    )
    if to_user is not None and (by is None or to_user.pk != by.pk):
        notify(
            to_user,
            title=_("A conversation was given to you"),
            body=_("%(contact)s, by %(name)s")
            % {"contact": conversation.contact.full_name, "name": by.full_name if by else _("auto-assign")},
            link=conversation_url(conversation),
            kind="assigned",
        )
    conversation_changed(conversation, "assigned")
    return True


def set_team(conversation: Conversation, team: Team | None, *, by) -> bool:
    if conversation.team_id == (team.pk if team else None):
        return False
    conversation.team = team
    conversation.save(update_fields=["team", "updated_at"])
    add_event(conversation, ConversationEvent.Kind.TEAM, user=by, team=team.name if team else "")
    conversation_changed(conversation, "team")
    return True


def set_status(
    conversation: Conversation, status: str, *, by, snooze_until=None, survey: bool = True
) -> bool:
    if status not in Conversation.Status.values:
        raise ValueError(status)
    if status == conversation.status and status != Conversation.Status.SNOOZED:
        return False
    now = timezone.now()
    conversation.status = status
    conversation.snoozed_until = snooze_until if status == Conversation.Status.SNOOZED else None
    conversation.resolved_at = now if status == Conversation.Status.RESOLVED else None
    if status == Conversation.Status.RESOLVED:
        conversation.unread_count = 0
    try:
        conversation.save(
            update_fields=["status", "snoozed_until", "resolved_at", "unread_count", "updated_at"]
        )
    except IntegrityError as exc:  # reopening while a newer open one exists for this contact
        raise SendRefused(_("This customer already has another open conversation on this channel.")) from exc
    add_event(
        conversation,
        ConversationEvent.Kind.STATUS,
        user=by,
        status=status,
        until=snooze_until.isoformat() if snooze_until else None,
    )
    if status == Conversation.Status.RESOLVED and survey and by is not None:
        from apps.tickets.services import send_survey

        send_survey(conversation=conversation, agent=conversation.assigned_to or by)
    if status == Conversation.Status.RESOLVED and conversation.visitor_id:
        from apps.channels import widget

        widget.push_conversation_state(conversation)
    conversation_changed(conversation, "status")
    return True


def set_priority(conversation: Conversation, priority: str, *, by) -> bool:
    if priority not in Conversation.Priority.values or priority == conversation.priority:
        return False
    conversation.priority = priority
    conversation.save(update_fields=["priority", "updated_at"])
    add_event(conversation, ConversationEvent.Kind.PRIORITY, user=by, priority=priority)
    conversation_changed(conversation, "priority")
    return True


def set_tags(conversation: Conversation, tags, *, by) -> bool:
    before = set(conversation.tags.values_list("pk", flat=True))
    after = {t.pk for t in tags}
    if before == after:
        return False
    conversation.tags.set(tags)
    add_event(conversation, ConversationEvent.Kind.TAGS, user=by, tags=[t.name for t in tags])
    conversation_changed(conversation, "tags")
    return True


def mark_read(conversation: Conversation, user) -> None:
    """The agent opened it: unread count 0, and the customer sees blue ticks where supported."""
    if conversation.unread_count == 0:
        return
    Conversation.objects.filter(pk=conversation.pk).update(unread_count=0)
    conversation.unread_count = 0
    last_in = (
        conversation.messages.filter(direction=Message.Direction.IN)
        .exclude(provider_message_id="")
        .order_by("-id")
        .first()
    )
    if last_in is not None and conversation.channel_account.type == "whatsapp":
        from .tasks import mark_read_at_provider

        transaction.on_commit(lambda: mark_read_at_provider.delay(last_in.pk))
    conversation_changed(conversation, "read")


def typing(user, conversation: Conversation, *, note: bool = False, stopped: bool = False) -> None:
    push_to_company(
        conversation.company_id,
        "inbox.typing",
        {
            "conversation": str(conversation.public_id),
            "user_id": user.pk,
            "name": user.full_name,
            "note": note,
            "stopped": stopped,
        },
        on_commit=False,
    )
    if not note and conversation.visitor_id and conversation.channel_account.type == "webchat":
        from apps.channels import widget

        widget.push_typing(conversation, user, stopped=stopped)


# --- Auto-assign ----------------------------------------------------------------------------------
def online_user_ids(company_id: int) -> set[int]:
    try:
        return set(get_presence().online_user_ids(scope_key(company_id)))
    except Exception:  # noqa: BLE001 - Redis down: treat nobody as online rather than failing a message
        log.warning("presence unavailable for auto-assign", exc_info=True)
        return set()


def auto_assign(conversation: Conversation) -> User | None:
    """Pick an agent for a new (or reopened) unassigned conversation, by the company's rule."""
    company_settings = getattr(conversation.company, "settings", None)
    if company_settings is None or company_settings.auto_assign_mode == "manual":
        return None
    team = conversation.team
    if team is not None and not team.auto_assign:
        return None
    people = users_with_perm(conversation.company_id, "inbox.reply")
    if team is not None:
        people = people.filter(teams=team)
    people = list(
        people.annotate(open_count=Count("conversations", filter=~Q(conversations__status="resolved")))
    )
    if company_settings.auto_assign_online_only:
        online = online_user_ids(conversation.company_id)
        people = [p for p in people if p.pk in online and p.availability == User.Availability.ONLINE]
    people = [p for p in people if p.open_count < (p.max_open_chats or 1)]
    if not people:
        return None
    chosen = None
    if company_settings.auto_assign_sticky:
        last = (
            Conversation.objects.filter(contact=conversation.contact, assigned_to__isnull=False)
            .exclude(pk=conversation.pk)
            .order_by("-last_message_at")
            .values_list("assigned_to_id", flat=True)
            .first()
        )
        chosen = next((p for p in people if p.pk == last), None)
    if chosen is None and company_settings.auto_assign_mode == "least_busy":
        chosen = min(people, key=lambda p: (p.open_count, p.pk))
    if chosen is None:  # round-robin: the next person after the last one chosen
        key = f"inbox:rr:{conversation.company_id}:{team.pk if team else 0}"
        last_id = cache.get(key) or 0
        ordered = sorted(people, key=lambda p: p.pk)
        chosen = next((p for p in ordered if p.pk > last_id), ordered[0])
        cache.set(key, chosen.pk, 7 * 86400)
    assign(conversation, chosen, by=None)
    return chosen


# --- Away message ---------------------------------------------------------------------------------
def is_open_now(company, at=None) -> bool:
    """Inside the company's business hours (in its timezone), not on a holiday."""
    from apps.companies.hours import is_open

    return is_open(company, at)


def maybe_send_away_message(conversation: Conversation, inbound: InboundMessage) -> None:
    """Outside business hours, answer once (per 12 hours) with the company's away message."""
    company_settings = getattr(conversation.company, "settings", None)
    text = (company_settings.away_message or "").strip() if company_settings else ""
    if not text or conversation.channel_account.type == "email" or is_open_now(conversation.company):
        return
    if (inbound.payload or {}).get("email", {}).get("auto"):
        return
    now = timezone.now()
    if conversation.away_sent_at and conversation.away_sent_at > now - dt.timedelta(hours=12):
        return
    adapter = get_adapter(conversation.channel_account)
    if not adapter.can_send_free_text(conversation) and conversation.last_inbound_at is None:
        return
    if not _may_send_automatic(conversation):
        return
    Conversation.objects.filter(pk=conversation.pk).update(away_sent_at=now)
    conversation.away_sent_at = now
    message = Message.objects.create(
        company_id=conversation.company_id,
        conversation=conversation,
        channel_account=conversation.channel_account,
        direction=Message.Direction.OUT,
        sender_type=Message.Sender.BOT,
        kind=Message.Kind.TEXT,
        body=text,
        status=Message.Status.QUEUED,
        payload={"away": True},
    )
    from .tasks import deliver_message

    transaction.on_commit(lambda: deliver_message.delay(message.pk))
    message_added(message)


def send_bot_message(conversation: Conversation, text: str, *, payload: dict | None = None) -> Message | None:
    """A message from the system (welcome, menu bot, survey link, automation reply), queued for
    delivery like an agent's reply. Not sent when the channel cannot carry it right now."""
    text = (text or "").strip()
    if not text:
        return None
    channel = conversation.channel_account
    if channel.status == ChannelAccount.Status.DISABLED:
        return None
    if channel.type == "webchat" and conversation.visitor_id is None:
        return None
    if not get_adapter(channel).can_send_free_text(conversation):
        return None
    if not _may_send_automatic(conversation):
        return None
    now = timezone.now()
    message = Message.objects.create(
        company_id=conversation.company_id,
        conversation=conversation,
        channel_account=channel,
        direction=Message.Direction.OUT,
        sender_type=Message.Sender.BOT,
        kind=Message.Kind.EMAIL if channel.type == "email" else Message.Kind.TEXT,
        body=text,
        status=Message.Status.QUEUED,
        payload=payload or {},
    )
    Conversation.objects.filter(pk=conversation.pk).update(
        last_message_at=now,
        last_message_preview=message.preview,
        last_message_direction=message.direction,
    )
    from .tasks import deliver_message

    transaction.on_commit(lambda: deliver_message.delay(message.pk))
    message_added(message)
    return message


# --- Scheduled jobs -------------------------------------------------------------------------------
def wake_snoozed(now=None) -> int:
    now = now or timezone.now()
    count = 0
    for conversation in Conversation.objects.filter(
        status=Conversation.Status.SNOOZED, snoozed_until__lte=now
    ):
        with transaction.atomic():
            set_status(conversation, Conversation.Status.OPEN, by=None)
            if conversation.assigned_to_id:
                notify(
                    conversation.assigned_to,
                    title=_("A snoozed conversation is back"),
                    body=conversation.contact.full_name,
                    link=conversation_url(conversation),
                    kind="snooze",
                )
        count += 1
    return count


# Every retry of a send is over after about 6.5 minutes (tasks.RETRY_DELAYS).
STUCK_AFTER = dt.timedelta(minutes=15)


def fail_stuck_messages(now=None) -> int:
    """A reply still "Sending" long after its last retry (a worker stopped half-way, an unexpected
    error) is shown as not sent, so the agent sees it and can try again."""
    now = now or timezone.now()
    count = 0
    stuck = Message.objects.filter(status=Message.Status.QUEUED, updated_at__lt=now - STUCK_AFTER)
    for message in stuck.select_related("conversation")[:500]:
        error = _("Not sent. Check the connection and try again.")
        moved = Message.objects.filter(pk=message.pk, status=Message.Status.QUEUED).update(
            status=Message.Status.FAILED, error=error, updated_at=now
        )
        if moved:
            message.status, message.error = Message.Status.FAILED, error
            message_status_changed(message)
            count += 1
    return count


def alert_unassigned(now=None) -> int:
    """Tell people who assign work about conversations nobody took for too long (once each)."""
    now = now or timezone.now()
    waiting = (
        Conversation.objects.filter(
            status=Conversation.Status.OPEN,
            assigned_to__isnull=True,
            waiting_since__isnull=False,
            unassigned_alerted_at__isnull=True,
        )
        .select_related("company__settings", "contact")
        .order_by("waiting_since")[:500]
    )
    sent = 0
    for conversation in waiting:
        minutes = getattr(conversation.company.settings, "unassigned_alert_minutes", 10)
        if not minutes or conversation.waiting_since > now - dt.timedelta(minutes=minutes):
            continue
        Conversation.objects.filter(pk=conversation.pk).update(unassigned_alerted_at=now)
        for person in users_with_perm(conversation.company_id, "inbox.assign"):
            notify(
                person,
                title=_("Waiting for %(minutes)s minutes, nobody assigned") % {"minutes": minutes},
                body=conversation.contact.full_name,
                link=conversation_url(conversation),
                kind="warning",
            )
        sent += 1
    return sent


def hand_over_conversations(user, to_user=None) -> int:
    """A user is deactivated: their open conversations go to `to_user` or back to unassigned."""
    open_ones = Conversation.objects.filter(assigned_to=user).exclude(status=Conversation.Status.RESOLVED)
    count = 0
    for conversation in open_ones:
        assign(conversation, to_user, by=None)
        count += 1
    return count


# --- Numbers for the dashboard --------------------------------------------------------------------
def inbox_stats(company, user) -> dict:
    base = visible_conversations(user, company)
    local_today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    open_qs = base.filter(status=Conversation.Status.OPEN)
    responded = base.filter(first_response_at__gte=local_today - dt.timedelta(days=6)).values_list(
        "created_at", "first_response_at"
    )
    waits = [(answered - started).total_seconds() for started, answered in responded if answered >= started]
    return {
        "open": open_qs.count(),
        "mine": open_qs.filter(assigned_to=user).count(),
        "unassigned": open_qs.filter(assigned_to__isnull=True).count(),
        "waiting": open_qs.filter(waiting_since__isnull=False).count(),
        "resolved_today": base.filter(resolved_at__gte=local_today).count(),
        "avg_first_response": int(sum(waits) / len(waits)) if waits else None,
    }


def folder_counts(user, company) -> dict:
    """Open conversations per folder, for the inbox's left column and the menu badge."""
    base = visible_conversations(user, company).exclude(status=Conversation.Status.RESOLVED)
    counts = base.aggregate(
        mine=Count("pk", filter=Q(assigned_to=user)),
        mine_unread=Count("pk", filter=Q(assigned_to=user, unread_count__gt=0)),
        unassigned=Count("pk", filter=Q(assigned_to__isnull=True)),
        all=Count("pk"),
    )
    teams = team_ids(user)
    counts["team"] = base.filter(team__in=teams).count() if teams else 0
    return counts


def normalize_address(channel_type: str, raw: str, company) -> str:
    if channel_type in ("sms", "whatsapp"):
        return normalize_phone(raw, company_region(company))
    if channel_type == "email":
        return normalize_email(raw)
    return raw
