"""The rule engine: when <trigger> and <conditions> then <actions>.

Rules run in their order (Settings -> Automation); a rule with "stop after" ends the run.
Each action runs in its own savepoint: a failing action is logged and never undoes the
message or ticket that started the run. Rules started by other rules go one level deep at most.

    engine.run("message_received", company, conversation=c, message=m)

Called by the inbox (message received, conversation created), tickets (created), sales (deal
stage changed), contacts (created by hand or from a channel) and the "automation-idle" job.
Contact imports do not run rules.
"""

from __future__ import annotations

import contextvars
import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlparse

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .models import AutomationLog, AutomationRule

log = logging.getLogger(__name__)
_depth = contextvars.ContextVar("automation_depth", default=0)
MAX_DEPTH = 2
T = AutomationRule.Trigger
MESSAGE_TRIGGERS = {T.MESSAGE_RECEIVED, T.CONVERSATION_CREATED}
CONVERSATION_TRIGGERS = {T.MESSAGE_RECEIVED, T.CONVERSATION_CREATED, T.CONVERSATION_IDLE}


@dataclass
class Context:
    company: object
    trigger: str
    conversation: object = None
    message: object = None
    ticket: object = None
    deal: object = None
    contact: object = None
    extra: dict = field(default_factory=dict)

    @property
    def object_type(self) -> str:
        for name in ("ticket", "deal", "conversation", "contact"):
            if getattr(self, name) is not None:
                return name
        return "none"

    @property
    def object_id(self) -> str:
        obj = getattr(self, self.object_type, None)
        return str(obj.public_id) if obj is not None else ""


# --- What a rule can check ------------------------------------------------------------------------
TEXT_OPS = [
    ("contains", _("contains")),
    ("not_contains", _("does not contain")),
    ("equals", _("is exactly")),
    ("starts_with", _("starts with")),
    ("any_word", _("has any of these words (comma between)")),
]
IS_OPS = [("is", _("is")), ("is_not", _("is not"))]
HAS_OPS = [("has", _("has")), ("has_not", _("does not have"))]
NUMBER_OPS = [("gte", _("at least")), ("lte", _("at most"))]

CONDITION_FIELDS = {
    "message_text": {
        "label": _("Message text"),
        "type": "text",
        "ops": TEXT_OPS,
        "triggers": MESSAGE_TRIGGERS,
    },
    "channel_type": {
        "label": _("Channel type"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED},
    },
    "channel": {
        "label": _("Channel"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED},
    },
    "business_hours": {
        "label": _("Time"),
        "type": "choice",
        "ops": [("is", _("is"))],
        "triggers": set(T.values),
    },
    "assigned": {
        "label": _("Assigned to someone"),
        "type": "choice",
        "ops": [("is", _("is"))],
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED},
    },
    "team": {
        "label": _("Team"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED},
    },
    "priority": {
        "label": _("Priority"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED},
    },
    "last_message_from": {
        "label": _("Last message from"),
        "type": "choice",
        "ops": [("is", _("is"))],
        "triggers": {T.CONVERSATION_IDLE},
    },
    "contact_tag": {"label": _("Contact tag"), "type": "choice", "ops": HAS_OPS, "triggers": set(T.values)},
    "contact_stage": {
        "label": _("Contact stage"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": set(T.values),
    },
    "contact_source": {
        "label": _("Contact came from"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": {T.CONTACT_CREATED},
    },
    "ticket_category": {
        "label": _("Ticket category"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": {T.TICKET_CREATED},
    },
    "ticket_subject": {
        "label": _("Ticket subject"),
        "type": "text",
        "ops": TEXT_OPS,
        "triggers": {T.TICKET_CREATED},
    },
    "deal_pipeline": {
        "label": _("Pipeline"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": {T.DEAL_STAGE_CHANGED},
    },
    "deal_stage": {
        "label": _("New stage"),
        "type": "choice",
        "ops": IS_OPS,
        "triggers": {T.DEAL_STAGE_CHANGED},
    },
    "deal_value": {
        "label": _("Deal value"),
        "type": "number",
        "ops": NUMBER_OPS,
        "triggers": {T.DEAL_STAGE_CHANGED},
    },
}

# --- What a rule can do ---------------------------------------------------------------------------
ACTIONS = {
    "assign_user": {
        "label": _("Assign to a person"),
        "params": ["user"],
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED, T.DEAL_STAGE_CHANGED},
    },
    "assign_team": {
        "label": _("Send to a team"),
        "params": ["team"],
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED},
    },
    "auto_assign": {
        "label": _("Give to the next free person (auto-assign)"),
        "params": [],
        "triggers": CONVERSATION_TRIGGERS,
    },
    "tag_conversation": {
        "label": _("Tag the conversation"),
        "params": ["tag"],
        "triggers": CONVERSATION_TRIGGERS,
    },
    "tag_contact": {"label": _("Tag the contact"), "params": ["tag"], "triggers": set(T.values)},
    "set_contact_stage": {
        "label": _("Set the contact stage"),
        "params": ["contact_stage"],
        "triggers": set(T.values),
    },
    "reply": {"label": _("Reply to the customer"), "params": ["text"], "triggers": CONVERSATION_TRIGGERS},
    "set_priority": {
        "label": _("Set the priority"),
        "params": ["priority"],
        "triggers": CONVERSATION_TRIGGERS | {T.TICKET_CREATED},
    },
    "create_ticket": {
        "label": _("Create a ticket"),
        "params": ["category", "priority"],
        "triggers": CONVERSATION_TRIGGERS,
    },
    "resolve": {"label": _("Resolve the conversation"), "params": [], "triggers": CONVERSATION_TRIGGERS},
    "notify": {"label": _("Notify"), "params": ["who", "text"], "triggers": set(T.values)},
    "webhook": {"label": _("Call a webhook (POST JSON)"), "params": ["url"], "triggers": set(T.values)},
}


def _text_match(value: str, op: str, wanted: str) -> bool:
    value, wanted = (value or "").casefold(), (wanted or "").casefold().strip()
    if op == "contains":
        return bool(wanted) and wanted in value
    if op == "not_contains":
        return not wanted or wanted not in value
    if op == "equals":
        return value.strip() == wanted
    if op == "starts_with":
        return bool(wanted) and value.strip().startswith(wanted)
    if op == "any_word":
        words = [w.strip() for w in wanted.split(",") if w.strip()]
        return any(w in value for w in words)
    return False


def _value(ctx: Context, name: str):
    conversation, ticket, deal, contact = ctx.conversation, ctx.ticket, ctx.deal, ctx.contact
    contact = (
        contact or (conversation.contact if conversation else None) or (ticket.contact if ticket else None)
    )
    channel = (
        conversation.channel_account
        if conversation
        else (ticket.conversation.channel_account if ticket and ticket.conversation_id else None)
    )
    if name == "message_text":
        return ctx.message.body if ctx.message else ""
    if name == "channel_type":
        return channel.type if channel else ""
    if name == "channel":
        return str(channel.public_id) if channel else ""
    if name == "business_hours":
        from apps.companies.hours import is_open

        return "open" if is_open(ctx.company) else "closed"
    target = ticket if ticket is not None and ctx.trigger == T.TICKET_CREATED else conversation
    if name == "assigned":
        return "yes" if target is not None and target.assigned_to_id else "no"
    if name == "team":
        return str(target.team.public_id) if target is not None and target.team_id else ""
    if name == "priority":
        return target.priority if target is not None else ""
    if name == "last_message_from":
        return "customer" if conversation and conversation.last_message_direction == "in" else "agent"
    if name == "contact_tag":
        return {str(t.public_id) for t in contact.tags.all()} if contact else set()
    if name == "contact_stage":
        return contact.lifecycle_stage if contact else ""
    if name == "contact_source":
        return contact.source if contact else ""
    if name == "ticket_category":
        return str(ticket.category.public_id) if ticket and ticket.category_id else ""
    if name == "ticket_subject":
        return ticket.subject if ticket else ""
    if name == "deal_pipeline":
        return str(deal.pipeline.public_id) if deal else ""
    if name == "deal_stage":
        return str(deal.stage.public_id) if deal else ""
    if name == "deal_value":
        return deal.value if deal else 0
    return None


def condition_met(ctx: Context, condition: dict) -> bool:
    name, op, wanted = condition.get("field"), condition.get("op"), condition.get("value", "")
    spec = CONDITION_FIELDS.get(name)
    if spec is None:
        return False
    value = _value(ctx, name)
    if spec["type"] == "text":
        return _text_match(value, op, str(wanted))
    if spec["type"] == "number":
        try:
            number, limit = float(value or 0), float(wanted)
        except (TypeError, ValueError):
            return False
        return number >= limit if op == "gte" else number <= limit
    if op in ("has", "has_not"):
        found = str(wanted) in (value or set())
        return found if op == "has" else not found
    if op == "is_not":
        return str(value) != str(wanted)
    return str(value) == str(wanted)


def matches(rule: AutomationRule, ctx: Context) -> bool:
    conditions = [c for c in rule.conditions or [] if isinstance(c, dict)]
    if not conditions:
        return True
    results = (condition_met(ctx, c) for c in conditions)
    return any(results) if rule.match == AutomationRule.Match.ANY else all(results)


# --- Running --------------------------------------------------------------------------------------
def rules_for(company, trigger: str):
    return list(
        AutomationRule.objects.for_company(company)
        .filter(trigger=trigger, is_active=True)
        .order_by("sort_order", "id")
    )


def run(
    trigger: str,
    company,
    *,
    conversation=None,
    message=None,
    ticket=None,
    deal=None,
    contact=None,
    extra: dict | None = None,
    rules=None,
    stamp: str = "",
) -> list[AutomationLog]:
    if company is None or not company.has_feature("automation"):
        return []
    depth = _depth.get()
    if depth >= MAX_DEPTH:
        return []
    ctx = Context(
        company=company,
        trigger=trigger,
        conversation=conversation,
        message=message,
        ticket=ticket,
        deal=deal,
        contact=contact,
        extra=extra or {},
    )
    token = _depth.set(depth + 1)
    logs = []
    try:
        for rule in rules if rules is not None else rules_for(company, trigger):
            try:
                if not matches(rule, ctx):
                    continue
            except Exception:  # noqa: BLE001 - a broken condition skips the rule
                log.exception("Automation rule %s: condition failed", rule.pk)
                continue
            logs.append(_do(rule, ctx, stamp=stamp))
            if rule.stop_after:
                break
    finally:
        _depth.reset(token)
    return logs


def _do(rule: AutomationRule, ctx: Context, *, stamp: str = "") -> AutomationLog:
    results = []
    for action in rule.actions or []:
        if not isinstance(action, dict):
            continue
        kind = action.get("type")
        try:
            with transaction.atomic():
                note = ACTION_HANDLERS[kind](rule, ctx, action)
            results.append({"type": kind, "ok": True, "note": note or ""})
        except Exception as exc:  # noqa: BLE001 - logged, the next action still runs
            log.warning("Automation rule %s action %s failed: %s", rule.pk, kind, exc)
            results.append({"type": kind, "ok": False, "note": str(exc)[:200]})
    failed = sum(1 for r in results if not r["ok"])
    result = (
        AutomationLog.Result.DONE
        if not failed
        else (AutomationLog.Result.FAILED if failed == len(results) else AutomationLog.Result.PARTLY)
    )
    AutomationRule.objects.filter(pk=rule.pk).update(run_count=F("run_count") + 1, last_run_at=timezone.now())
    return AutomationLog.objects.create(
        company=ctx.company,
        rule=rule,
        trigger=ctx.trigger,
        object_type=ctx.object_type,
        object_id=ctx.object_id,
        stamp=stamp,
        result=result,
        detail=results,
    )


class ActionSkipped(Exception):
    """The action does not apply here (e.g. no conversation)."""


def _need(obj, what: str):
    if obj is None:
        raise ActionSkipped(f"no {what}")
    return obj


def _uuid(value) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError as exc:
        raise ActionSkipped("bad id") from exc


def _person(ctx, value):
    from apps.accounts.models import User

    person = User.objects.filter(
        company=ctx.company, status=User.Status.ACTIVE, public_id=_uuid(value)
    ).first()
    return _need(person, "person")


def _team(ctx, value):
    from apps.rbac.models import Team

    return _need(Team.objects.filter(company=ctx.company, public_id=_uuid(value)).first(), "team")


def _tag(ctx, value):
    from apps.crm.models import Tag

    return _need(Tag.objects.for_company(ctx.company).filter(public_id=_uuid(value)).first(), "tag")


def _contact(ctx):
    return (
        ctx.contact
        or (ctx.conversation.contact if ctx.conversation else None)
        or (ctx.ticket.contact if ctx.ticket else None)
        or (ctx.deal.contact if ctx.deal else None)
    )


def act_assign_user(rule, ctx, action):
    person = _person(ctx, action.get("user"))
    if ctx.trigger == T.TICKET_CREATED and ctx.ticket is not None:
        from apps.tickets import services as tickets

        tickets.assign(ctx.ticket, person, by=None)
    elif ctx.deal is not None:
        from apps.sales import services as sales

        sales.update_deal(ctx.deal, data={"owner": person}, by=None)
    else:
        from apps.inbox import services as inbox

        inbox.assign(_need(ctx.conversation, "conversation"), person, by=None)
    return person.full_name


def act_assign_team(rule, ctx, action):
    team = _team(ctx, action.get("team"))
    if ctx.trigger == T.TICKET_CREATED and ctx.ticket is not None:
        from apps.tickets import services as tickets

        tickets.set_team(ctx.ticket, team, by=None)
    else:
        from apps.inbox import services as inbox

        conversation = _need(ctx.conversation, "conversation")
        inbox.set_team(conversation, team, by=None)
        if conversation.assigned_to_id and not team.members.filter(pk=conversation.assigned_to_id).exists():
            inbox.assign(conversation, None, by=None)  # someone of the new team takes it
    return team.name


def act_auto_assign(rule, ctx, action):
    from apps.inbox import services as inbox

    conversation = _need(ctx.conversation, "conversation")
    if conversation.assigned_to_id:
        return "already assigned"
    person = inbox.auto_assign(conversation)
    return person.full_name if person else "nobody free"


def act_tag_conversation(rule, ctx, action):
    tag = _tag(ctx, action.get("tag"))
    conversation = _need(ctx.conversation, "conversation")
    from apps.inbox import services as inbox

    inbox.set_tags(conversation, [*conversation.tags.all(), tag], by=None)
    return tag.name


def act_tag_contact(rule, ctx, action):
    tag = _tag(ctx, action.get("tag"))
    contact = _need(_contact(ctx), "contact")
    contact.tags.add(tag)
    from apps.crm.services import contacts_changed

    contacts_changed(contact.company_id, [contact], what="tags")
    return tag.name


def act_set_contact_stage(rule, ctx, action):
    from apps.crm.models import Contact
    from apps.crm.services import update_contact

    contact = _need(_contact(ctx), "contact")
    stage = action.get("contact_stage")
    if stage not in Contact.Stage.values:
        raise ActionSkipped("bad stage")
    update_contact(contact, data={"lifecycle_stage": stage}, by=None)
    return stage


def act_reply(rule, ctx, action):
    from apps.inbox.services import send_bot_message

    conversation = _need(ctx.conversation, "conversation")
    contact = conversation.contact
    first = (contact.full_name.split() or [""])[0]
    text = (action.get("text") or "").replace("{name}", contact.full_name).replace("{first_name}", first)
    message = send_bot_message(conversation, text, payload={"automation": rule.pk})
    if message is None:
        raise ActionSkipped("the channel cannot send now")
    return ""


def act_set_priority(rule, ctx, action):
    priority = action.get("priority")
    if ctx.trigger == T.TICKET_CREATED and ctx.ticket is not None:
        from apps.tickets import services as tickets

        tickets.set_priority(ctx.ticket, priority, by=None)
    else:
        from apps.inbox import services as inbox

        inbox.set_priority(_need(ctx.conversation, "conversation"), priority, by=None)
    return priority


def act_create_ticket(rule, ctx, action):
    from apps.tickets import services as tickets
    from apps.tickets.models import Ticket, TicketCategory

    conversation = _need(ctx.conversation, "conversation")
    if Ticket.objects.filter(conversation=conversation, status__in=["open", "pending"]).exists():
        return "has an open ticket"
    extra = {}
    if action.get("category"):
        category = (
            TicketCategory.objects.for_company(ctx.company)
            .filter(public_id=_uuid(action["category"]))
            .first()
        )
        if category is not None:
            extra["category"] = category
    if action.get("priority") in Ticket.Priority.values:
        extra["priority"] = action["priority"]
    ticket = tickets.ticket_from_conversation(conversation, by=None, source=Ticket.Source.AUTOMATION, **extra)
    if conversation.assigned_to_id is None:
        tickets.assign(ticket, None, by=None)
    return ticket.code


def act_resolve(rule, ctx, action):
    from apps.inbox import services as inbox
    from apps.inbox.models import Conversation

    conversation = _need(ctx.conversation, "conversation")
    inbox.set_status(conversation, Conversation.Status.RESOLVED, by=None)
    return ""


def act_notify(rule, ctx, action):
    from django.urls import reverse

    from apps.inbox.services import users_with_perm
    from apps.notifications.services import notify

    who = action.get("who") or "assignee"
    target = ctx.ticket or ctx.deal or ctx.conversation
    if who == "assignee":
        person = getattr(target, "assigned_to", None) or getattr(target, "owner", None)
        people = [person] if person is not None else []
    elif who == "managers":
        code = "tickets.view_all" if ctx.ticket else ("deals.view_all" if ctx.deal else "inbox.view_all")
        people = list(users_with_perm(ctx.company.pk, code))
    else:
        people = [_person(ctx, who)]
    if ctx.ticket is not None:
        link = reverse("app:ticket_detail", args=[ctx.ticket.public_id])
    elif ctx.deal is not None:
        link = reverse("app:deal_detail", args=[ctx.deal.public_id])
    elif ctx.conversation is not None:
        link = reverse("app:inbox_conversation", args=[ctx.conversation.public_id])
    elif ctx.contact is not None:
        link = reverse("app:contact_detail", args=[ctx.contact.public_id])
    else:
        link = ""
    text = (action.get("text") or "").strip() or rule.name
    for person in people:
        notify(person, title=text[:200], body=rule.name, link=link, kind="automation")
    return str(len(people))


def act_webhook(rule, ctx, action):
    url = check_webhook_url(action.get("url") or "")
    payload = {
        "event": ctx.trigger,
        "rule": {"id": str(rule.public_id), "name": rule.name},
        "company": str(ctx.company.public_id),
        "at": timezone.now().isoformat(),
        "data": _payload(ctx),
    }
    from .tasks import call_webhook

    transaction.on_commit(lambda: call_webhook.delay(rule.pk, url, payload))
    return url


ACTION_HANDLERS = {
    "assign_user": act_assign_user,
    "assign_team": act_assign_team,
    "auto_assign": act_auto_assign,
    "tag_conversation": act_tag_conversation,
    "tag_contact": act_tag_contact,
    "set_contact_stage": act_set_contact_stage,
    "reply": act_reply,
    "set_priority": act_set_priority,
    "create_ticket": act_create_ticket,
    "resolve": act_resolve,
    "notify": act_notify,
    "webhook": act_webhook,
}


def _payload(ctx: Context) -> dict:
    data = {}
    contact = _contact(ctx)
    if contact is not None:
        data["contact"] = {
            "id": str(contact.public_id),
            "name": contact.full_name,
            "mobile": contact.mobile,
            "email": contact.email,
            "stage": contact.lifecycle_stage,
        }
    if ctx.conversation is not None:
        c = ctx.conversation
        data["conversation"] = {
            "id": str(c.public_id),
            "channel": c.channel_account.type,
            "status": c.status,
            "priority": c.priority,
        }
    if ctx.message is not None:
        data["message"] = {"id": str(ctx.message.public_id), "text": ctx.message.body[:4000]}
    if ctx.ticket is not None:
        t = ctx.ticket
        data["ticket"] = {
            "id": str(t.public_id),
            "code": t.code,
            "subject": t.subject,
            "priority": t.priority,
        }
    if ctx.deal is not None:
        d = ctx.deal
        data["deal"] = {
            "id": str(d.public_id),
            "title": d.title,
            "value": str(d.value),
            "currency": d.currency,
            "stage": d.stage.name,
            "status": d.status,
        }
    return data


# --- Webhooks -------------------------------------------------------------------------------------
class WebhookRefused(Exception):
    pass


def check_webhook_url(url: str) -> str:
    """HTTPS (or HTTP) to a public address only: rules must not reach the servers' own network."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        raise WebhookRefused(_("The webhook address must start with https://"))
    if getattr(settings, "AUTOMATION_ALLOW_PRIVATE_WEBHOOKS", False):
        return parsed.geturl()
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise WebhookRefused(_("The webhook address cannot be found")) from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise WebhookRefused(_("The webhook address is not on the public internet"))
    return parsed.geturl()


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def webhook_body(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
