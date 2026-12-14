"""Website chat widget: visitors, what their widget shows, and pushing to it over WebSocket.

A visitor is known by a random token kept in the widget's localStorage (only its hash is stored).
Every open widget tab of one visitor is in the socket group visitor_<id>; every widget of a company
is in widgets_<company id> (agents online / offline).
"""

from __future__ import annotations

import secrets

from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.core.realtime import send_now

from .adapters.base import InboundAttachment, InboundMessage, kind_for_mime
from .models import Visitor, WebWidget, token_hash

FILE_SALT = "widget-file"
FILE_MAX_AGE = 30 * 86400
NEW_VISITORS_PER_IP_HOUR = 30


def visitor_group(visitor_id: int) -> str:
    return f"visitor_{visitor_id}"


def widgets_group(company_id: int) -> str:
    return f"widgets_{company_id}"


def _send(group: str, event: str, data: dict, *, on_commit: bool = True) -> None:
    message = {"type": "widget.event", "event": event, "data": data}

    if on_commit:
        transaction.on_commit(lambda: send_now([(group, message)]))
    else:
        send_now([(group, message)])


# --- Visitors -------------------------------------------------------------------------------------
def find_visitor(widget: WebWidget, token: str) -> Visitor | None:
    if not token or len(token) > 100:
        return None
    return (
        Visitor.objects.filter(widget=widget, token_hash=token_hash(token)).select_related("contact").first()
    )


def may_create_visitor(ip: str | None) -> bool:
    key = f"widget:new-visitors:{ip or 'none'}"
    cache.add(key, 0, 3600)
    try:
        return cache.incr(key) <= NEW_VISITORS_PER_IP_HOUR
    except ValueError:  # expired between add and incr
        return True


def new_visitor(widget: WebWidget, *, ip: str | None, user_agent: str, language: str) -> tuple[Visitor, str]:
    token = secrets.token_urlsafe(32)
    visitor = Visitor.objects.create(
        company_id=widget.company_id,
        widget=widget,
        token_hash=token_hash(token),
        ip_address=ip,
        user_agent=user_agent[:255],
        language=language[:20],
    )
    return visitor, token


def visitor_name(visitor: Visitor) -> str:
    return visitor.name or _("Visitor %(code)s") % {"code": str(visitor.public_id)[:4].upper()}


def save_page(visitor: Visitor, *, url: str, title: str, referrer: str = "") -> None:
    fields = {"current_url": url[:1000], "current_title": title[:255], "last_seen_at": timezone.now()}
    if url and url != visitor.current_url:
        fields["pages_viewed"] = visitor.pages_viewed + 1
    if referrer and not visitor.referrer:
        fields["referrer"] = referrer[:1000]
    Visitor.objects.filter(pk=visitor.pk).update(**fields)
    for key, value in fields.items():
        setattr(visitor, key, value)
    conversation = visitor.conversations.exclude(status="resolved").order_by("-id").first()
    if conversation is not None:  # the agent's side panel shows the page live
        from apps.core.realtime import push_to_company

        push_to_company(
            visitor.company_id,
            "inbox.visitor",
            # Ids only: the whole company gets this event; the side panel fetches the details
            # with a permission check.
            {"id": str(conversation.public_id), "conversation": str(conversation.public_id)},
            on_commit=False,
        )


def save_prechat(visitor: Visitor, *, name: str, email: str, mobile: str) -> dict:
    """Check and store the pre-chat form. Returns {field: error} (empty = saved)."""
    from apps.crm.services import company_region, normalize_email, normalize_phone

    widget = visitor.widget
    rules = widget.prechat()
    errors = {}
    values = {"name": " ".join((name or "").split())[:150], "email": "", "mobile": ""}
    try:
        values["email"] = normalize_email(email)
    except ValueError:
        errors["email"] = _("Enter a valid email address.")
    try:
        values["mobile"] = normalize_phone(mobile, company_region(widget.company))
    except ValueError:
        errors["mobile"] = _("Enter a valid mobile number.")
    for field, rule in rules.items():
        if rule == "required" and not values[field] and field not in errors:
            errors[field] = _("This field is required.")
    if errors:
        return errors
    Visitor.objects.filter(pk=visitor.pk).update(**values)
    for key, value in values.items():
        setattr(visitor, key, value)
    if visitor.contact_id:  # fill what the contact record does not have yet
        contact = visitor.contact
        changed = []
        if values["name"] and contact.full_name.startswith(_("Visitor")):
            contact.full_name = values["name"]
            changed.append("full_name")
        if values["email"] and not contact.email:
            contact.email = values["email"]
            changed.append("email")
        if values["mobile"] and not contact.mobile:
            contact.mobile = values["mobile"]
            changed.append("mobile")
        if changed:
            contact.save(update_fields=[*changed, "updated_at"])
    return {}


def needs_prechat(visitor: Visitor) -> bool:
    widget = visitor.widget
    if not widget.prechat_enabled:
        return False
    rules = widget.prechat()
    return any(rule == "required" and not getattr(visitor, field) for field, rule in rules.items())


# --- What the widget shows ------------------------------------------------------------------------
def file_url(attachment, visitor_id: int) -> str:
    signed = signing.dumps({"a": attachment.pk, "v": visitor_id}, salt=FILE_SALT, compress=True)
    return reverse("widget:file", args=[signed])


def sender_label(message, widget: WebWidget) -> str:
    if message.direction == "in":
        return ""
    if message.sender_user_id and widget.show_agent_names:
        return message.sender_user.get_short_name()
    return widget.company.name


def serialize(message, visitor: Visitor) -> dict:
    widget = visitor.widget
    return {
        "id": str(message.public_id),
        "direction": message.direction,
        "kind": message.kind,
        "body": message.body,
        "status": message.status,
        "client_id": message.client_id,
        "sender": sender_label(message, widget),
        "initials": (message.sender_user.initials if message.sender_user_id else "")
        if widget.show_agent_names
        else "",
        "created_at": message.created_at.isoformat(),
        "attachments": [
            {"url": file_url(a, visitor.pk), "name": a.original_name, "mime": a.mime_type, "size": a.size}
            for a in message.attachments.all()
            if a.file
        ],
    }


def current_conversation(visitor: Visitor):
    return visitor.conversations.order_by("-id").first()


def history(visitor: Visitor, limit: int = 100) -> list[dict]:
    conversation = current_conversation(visitor)
    if conversation is None:
        return []
    messages = (
        conversation.messages.exclude(kind="note")
        .exclude(status="failed")
        .select_related("sender_user")
        .prefetch_related("attachments")
        .order_by("-id")[:limit]
    )
    return [serialize(m, visitor) for m in reversed(list(messages))]


def agents_online(company_id: int) -> bool:
    from apps.inbox.services import online_user_ids, users_with_perm

    online = online_user_ids(company_id)
    if not online:
        return False
    return (
        users_with_perm(company_id, "inbox.reply")
        .filter(pk__in=online, availability=User.Availability.ONLINE)
        .exists()
    )


def welcome(visitor: Visitor, token: str = "") -> dict:
    conversation = current_conversation(visitor)
    return {
        "token": token,
        "visitor": {
            "name": visitor.name,
            "email": visitor.email,
            "mobile": visitor.mobile,
            "needs_prechat": needs_prechat(visitor),
        },
        "messages": history(visitor),
        "conversation": {"status": conversation.status} if conversation else None,
        "online": agents_online(visitor.company_id),
    }


# --- Visitor -> inbox -----------------------------------------------------------------------------
def visitor_says(visitor: Visitor, *, text: str, client_id: str, files: list[tuple[str, str, bytes]] = ()):
    """A message from the widget. `files` = [(name, mime type, content)]. Returns the saved message
    (None if this client_id was already saved)."""
    from apps.inbox import services as inbox

    widget = visitor.widget
    channel = widget.channel_account
    attachments = [
        InboundAttachment(kind=kind_for_mime(mime), mime_type=mime, name=name, content=content)
        for name, mime, content in files
    ]
    kind = "text"
    if attachments and not text:
        kind = attachments[0].kind if len(attachments) == 1 else "file"
    inbound = InboundMessage(
        identity_type="website_chat",
        external_user_id=str(visitor.public_id),
        name=visitor_name(visitor),
        phone=visitor.mobile,
        email=visitor.email,
        match_contact=False,  # typed by the visitor, nobody checked it
        provider_message_id=f"v:{visitor.pk}:{client_id}"[:255] if client_id else "",
        kind=kind,
        body=text[:5000],
        attachments=attachments,
        payload={"page": {"url": visitor.current_url, "title": visitor.current_title}}
        if visitor.current_url
        else {},
    )
    message = inbox.receive(channel, inbound, visitor=visitor)
    if message is None:
        return None
    if visitor.contact_id != message.conversation.contact_id:
        Visitor.objects.filter(pk=visitor.pk).update(contact_id=message.conversation.contact_id)
        visitor.contact_id = message.conversation.contact_id
    message.client_id = client_id
    _send(visitor_group(visitor.pk), "message", serialize(message, visitor))
    return message


def mark_seen(visitor: Visitor, status: str) -> int:
    """The widget received ("delivered") or showed ("read") the agents' messages."""
    from apps.inbox.services import set_message_status

    conversation = current_conversation(visitor)
    if conversation is None:
        return 0
    wanted = ["sent"] if status == "delivered" else ["sent", "delivered"]
    changed = 0
    for message in conversation.messages.filter(direction="out", status__in=wanted).exclude(kind="note")[
        :200
    ]:
        if set_message_status(message, status):
            changed += 1
    return changed


# --- Inbox -> visitor -----------------------------------------------------------------------------
def push_message(message) -> None:
    visitor = message.conversation.visitor
    _send(visitor_group(visitor.pk), "message", serialize(message, visitor), on_commit=False)


def push_typing(conversation, user, *, stopped: bool = False) -> None:
    widget = conversation.visitor.widget
    name = user.get_short_name() if widget.show_agent_names else widget.company.name
    _send(
        visitor_group(conversation.visitor_id), "typing", {"name": name, "stopped": stopped}, on_commit=False
    )


def push_conversation_state(conversation) -> None:
    _send(visitor_group(conversation.visitor_id), "conversation", {"status": conversation.status})


def push_online(company_id: int) -> None:
    _send(widgets_group(company_id), "online", {"online": agents_online(company_id)}, on_commit=False)


def read_signed_file(signed: str) -> tuple[int, int] | None:
    try:
        data = signing.loads(signed, salt=FILE_SALT, max_age=FILE_MAX_AGE)
    except signing.BadSignature:
        return None
    return int(data["a"]), int(data["v"])
