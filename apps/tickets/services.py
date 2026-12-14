"""Helpdesk logic: ticket numbers, SLA timers in business hours, breach alerts and CSAT surveys.

SLA rules
  - The policy is the category's, else the company's default policy (Settings -> Helpdesk).
  - Due times count opening hours only when the policy says so (apps/companies/hours.py).
  - "Waiting for the customer" pauses the resolve timer; the time left is kept and the timer
    continues from there when the ticket opens again.
  - The first agent reply in the ticket's conversation (or a call / meeting / email logged on
    the ticket) is the first response.
  - The "sla-check" job (every minute) warns 15 minutes before a due time and raises a breach
    alert once when it passes: the assignee (or the team, or the managers) get a notification.

Live updates: tickets.changed {id}  ticket lists, the ticket page, contact pages.
"""

from __future__ import annotations

import datetime as dt

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Max, Q, QuerySet
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.companies import hours
from apps.companies.models import Company, CompanySettings
from apps.core.realtime import push_to_company
from apps.crm.services import system_event

from .models import CsatSurvey, SlaPolicy, Ticket, TicketCategory

WARN_BEFORE = dt.timedelta(minutes=15)

DEFAULT_TARGETS = {  # minutes of (business) time
    "urgent": {"first": 30, "resolve": 240},
    "high": {"first": 60, "resolve": 480},
    "normal": {"first": 240, "resolve": 1440},
    "low": {"first": 480, "resolve": 2880},
}


def tickets_changed(ticket: Ticket) -> None:
    data = {"id": str(ticket.public_id), "number": ticket.number}
    if ticket.contact_id:
        data["contact"] = str(ticket.contact.public_id)
    push_to_company(ticket.company_id, "tickets.changed", data)


# --- Who sees what --------------------------------------------------------------------------------
def visible_tickets(user, company: Company) -> QuerySet:
    """All tickets with "see all tickets"; else their own, the ones they created, and unassigned
    tickets of their teams (or with no team) so they can take them."""
    queryset = Ticket.objects.for_company(company)
    if user.can("tickets.view_all"):
        return queryset
    teams = list(user.teams.values_list("pk", flat=True))
    return queryset.filter(
        Q(assigned_to=user)
        | Q(created_by=user)
        | Q(assigned_to__isnull=True, team__isnull=True)
        | Q(assigned_to__isnull=True, team__in=teams)
    )


def can_see(user, ticket: Ticket) -> bool:
    return visible_tickets(user, ticket.company).filter(pk=ticket.pk).exists()


# --- SLA ------------------------------------------------------------------------------------------
def default_policy(company: Company) -> SlaPolicy:
    """The default policy; the first visit creates "Standard" with usual targets."""
    policy = SlaPolicy.objects.for_company(company).filter(is_default=True).first()
    if policy is not None:
        return policy
    policy = SlaPolicy.objects.for_company(company).first()
    if policy is not None:
        SlaPolicy.objects.filter(pk=policy.pk).update(is_default=True)
        policy.is_default = True
        return policy
    return SlaPolicy.objects.create(
        company=company, name="Standard", is_default=True, business_hours_only=True, targets=DEFAULT_TARGETS
    )


def policy_for(ticket: Ticket) -> SlaPolicy:
    if ticket.category_id and ticket.category.sla_policy_id:
        return ticket.category.sla_policy
    return default_policy(ticket.company)


def _add(policy: SlaPolicy, company, start: dt.datetime, minutes: int) -> dt.datetime | None:
    if not minutes:
        return None
    if policy.business_hours_only:
        return hours.add_business_minutes(company, start, minutes)
    return start + dt.timedelta(minutes=minutes)


def _left(policy: SlaPolicy, company, start: dt.datetime, end: dt.datetime) -> int:
    if policy.business_hours_only:
        return hours.business_seconds_between(company, start, end)
    return int((end - start).total_seconds())


def apply_sla(ticket: Ticket, *, policy: SlaPolicy | None = None) -> list[str]:
    """Set the due times from the ticket's start (on create and when priority / category change).
    Targets already met keep their result."""
    policy = policy or policy_for(ticket)
    start = ticket.created_at or timezone.now()
    ticket.sla_policy = policy
    fields = ["sla_policy"]
    if ticket.first_response_at is None:
        ticket.first_response_due = _add(
            policy, ticket.company, start, policy.minutes(ticket.priority, "first")
        )
        ticket.first_response_breached = False
        ticket.first_response_warned = False
        fields += ["first_response_due", "first_response_breached", "first_response_warned"]
    if ticket.resolved_at is None:
        due = _add(policy, ticket.company, start, policy.minutes(ticket.priority, "resolve"))
        if due is not None and ticket.sla_paused_at is not None:
            # waiting for the customer: keep what was left of the new target at the pause
            ticket.sla_resolve_left = _left(policy, ticket.company, ticket.sla_paused_at, due)
        ticket.resolve_due = due
        ticket.resolve_breached = False
        ticket.resolve_warned = False
        fields += ["resolve_due", "resolve_breached", "resolve_warned", "sla_resolve_left"]
    return fields


def _pause(ticket: Ticket, now: dt.datetime) -> list[str]:
    if ticket.sla_paused_at is not None:
        return []
    ticket.sla_paused_at = now
    fields = ["sla_paused_at"]
    if ticket.resolve_due is not None:
        policy = ticket.sla_policy or policy_for(ticket)
        ticket.sla_resolve_left = _left(policy, ticket.company, now, ticket.resolve_due)
        fields.append("sla_resolve_left")
    return fields


def _resume(ticket: Ticket, now: dt.datetime) -> list[str]:
    if ticket.sla_paused_at is None:
        return []
    fields = ["sla_paused_at", "sla_resolve_left", "resolve_due", "resolve_warned"]
    if ticket.resolve_due is not None and ticket.sla_resolve_left is not None:
        left = ticket.sla_resolve_left
        if left > 0:
            policy = ticket.sla_policy or policy_for(ticket)
            ticket.resolve_due = _add(policy, ticket.company, now, max(1, round(left / 60)))
            ticket.resolve_warned = False
    ticket.sla_paused_at = None
    ticket.sla_resolve_left = None
    return fields


# --- Create and change ----------------------------------------------------------------------------
def next_number(company: Company) -> int:
    """Next ticket number of the company (the settings row is locked meanwhile)."""
    CompanySettings.objects.select_for_update().filter(company=company).first()
    top = Ticket.objects.filter(company=company).aggregate(n=Max("number"))["n"] or 0
    return top + 1


def create_ticket(
    company: Company,
    *,
    data: dict,
    by: User | None,
    conversation=None,
    source: str = Ticket.Source.MANUAL,
) -> Ticket:
    contact = data.get("contact") or (conversation.contact if conversation is not None else None)
    category = data.get("category")
    team = data.get("team") or (category.team if category is not None and category.team_id else None)
    for _try in range(3):
        try:
            with transaction.atomic():
                ticket = Ticket(
                    company=company,
                    number=next_number(company),
                    subject=(data.get("subject") or "").strip()[:255] or _("Support request"),
                    description=data.get("description") or "",
                    contact=contact,
                    conversation=conversation,
                    category=category,
                    priority=data.get("priority") or Ticket.Priority.NORMAL,
                    assigned_to=data.get("assigned_to"),
                    team=team,
                    source=source,
                    created_by=by,
                )
                ticket.created_at = timezone.now()
                apply_sla(ticket)
                ticket.save()
                system_event(
                    company,
                    contact=contact,
                    ticket=ticket,
                    user=by,
                    event="ticket_created",
                    code=ticket.code,
                    subject=ticket.subject,
                )
            break
        except IntegrityError:  # two tickets took the same number at once: try the next one
            continue
    else:
        raise RuntimeError("Could not number the ticket")
    if conversation is not None:
        from apps.inbox.models import ConversationEvent
        from apps.inbox.services import add_event, conversation_changed

        add_event(
            conversation,
            ConversationEvent.Kind.TICKET,
            user=by,
            ticket=str(ticket.public_id),
            code=ticket.code,
        )
        conversation_changed(conversation, "ticket")
    _notify_assignee(ticket, by)
    tickets_changed(ticket)
    from apps.automation import engine

    engine.run("ticket_created", company, ticket=ticket, contact=contact, conversation=conversation)
    from apps.api import events

    events.ticket_created(ticket)
    return ticket


def ticket_from_conversation(conversation, *, by, source=Ticket.Source.CONVERSATION, **extra) -> Ticket:
    """One click in the inbox: a ticket about this conversation, for whoever handles it."""
    subject = conversation.subject
    if not subject:
        last = (
            conversation.messages.filter(direction="in")
            .exclude(body="")
            .order_by("-id")
            .values_list("body", flat=True)
            .first()
        )
        lines = (last or "").strip().splitlines()
        subject = lines[0][:120] if lines else ""
    data = {
        "subject": subject or _("Request from %(name)s") % {"name": conversation.contact.full_name},
        "priority": conversation.priority,
        "assigned_to": conversation.assigned_to or by,
        "team": conversation.team,
        **extra,
    }
    return create_ticket(conversation.company, data=data, by=by, conversation=conversation, source=source)


def _event(ticket: Ticket, by, event: str, **data) -> None:
    system_event(
        ticket.company, contact=ticket.contact, ticket=ticket, user=by, event=event, code=ticket.code, **data
    )


def set_status(ticket: Ticket, status: str, *, by) -> bool:
    if status not in Ticket.Status.values or status == ticket.status:
        return False
    now = timezone.now()
    old = ticket.status
    fields = ["status", "updated_at"]
    with transaction.atomic():
        ticket = (
            Ticket.objects.select_for_update(of=("self",))
            .select_related("company__settings", "sla_policy")
            .get(pk=ticket.pk)
        )
        ticket.status = status
        if status == Ticket.Status.PENDING:
            fields += _pause(ticket, now)
        elif old == Ticket.Status.PENDING:
            fields += _resume(ticket, now)
        if status in (Ticket.Status.RESOLVED, Ticket.Status.CLOSED):
            if ticket.resolved_at is None:
                ticket.resolved_at = now
                fields.append("resolved_at")
            if ticket.sla_paused_at is not None:
                ticket.sla_paused_at, ticket.sla_resolve_left = None, None
                fields += ["sla_paused_at", "sla_resolve_left"]
            if status == Ticket.Status.CLOSED:
                ticket.closed_at = now
                fields.append("closed_at")
        else:  # opened again
            if ticket.resolved_at is not None:
                ticket.resolved_at = None
                fields.append("resolved_at")
            ticket.closed_at = None
            fields.append("closed_at")
        ticket.save(update_fields=list(dict.fromkeys(fields)))
        _event(ticket, by, "ticket_status", old=old, new=status)
    tickets_changed(ticket)
    from apps.api import events

    events.ticket_status_changed(ticket, old)
    if status == Ticket.Status.RESOLVED and old not in (Ticket.Status.RESOLVED, Ticket.Status.CLOSED):
        send_survey(ticket=ticket, agent=ticket.assigned_to or by)
    return True


def set_priority(ticket: Ticket, priority: str, *, by) -> bool:
    if priority not in Ticket.Priority.values or priority == ticket.priority:
        return False
    old = ticket.priority
    ticket.priority = priority
    fields = apply_sla(ticket, policy=ticket.sla_policy or None)
    ticket.save(update_fields=["priority", "updated_at", *fields])
    _event(ticket, by, "ticket_priority", old=old, new=priority)
    tickets_changed(ticket)
    return True


def set_category(ticket: Ticket, category: TicketCategory | None, *, by) -> bool:
    if (category.pk if category else None) == ticket.category_id:
        return False
    ticket.category = category
    fields = apply_sla(ticket)  # the category may bring its own SLA policy
    if category is not None and category.team_id and ticket.team_id is None:
        ticket.team = category.team
        fields.append("team")
    ticket.save(update_fields=["category", "updated_at", *fields])
    _event(ticket, by, "ticket_category", new=category.name if category else "")
    tickets_changed(ticket)
    return True


def assign(ticket: Ticket, user: User | None, *, by) -> bool:
    if (user.pk if user else None) == ticket.assigned_to_id:
        return False
    ticket.assigned_to = user
    ticket.save(update_fields=["assigned_to", "updated_at"])
    _event(ticket, by, "ticket_assigned", name=user.full_name if user else "")
    _notify_assignee(ticket, by)
    tickets_changed(ticket)
    return True


def set_team(ticket: Ticket, team, *, by) -> bool:
    if (team.pk if team else None) == ticket.team_id:
        return False
    ticket.team = team
    ticket.save(update_fields=["team", "updated_at"])
    _event(ticket, by, "ticket_team", name=team.name if team else "")
    tickets_changed(ticket)
    return True


def update_details(ticket: Ticket, *, subject: str, description: str, contact, by) -> bool:
    changed = False
    for field, value in (
        ("subject", subject.strip()[:255] or ticket.subject),
        ("description", description),
        ("contact", contact),
    ):
        if getattr(ticket, field) != value:
            setattr(ticket, field, value)
            changed = True
    if changed:
        ticket.save(update_fields=["subject", "description", "contact", "updated_at"])
        tickets_changed(ticket)
    return changed


def first_response(ticket: Ticket, *, at: dt.datetime | None = None) -> bool:
    """The customer got the first answer (counts once)."""
    at = at or timezone.now()
    updated = Ticket.objects.filter(pk=ticket.pk, first_response_at__isnull=True).update(
        first_response_at=at, updated_at=at
    )
    if updated:
        ticket.first_response_at = at
        tickets_changed(ticket)
    return bool(updated)


def agent_replied(conversation, *, at=None) -> None:
    """Called by the inbox when an agent sends a reply: the conversation's open tickets have
    their first response now."""
    for ticket in Ticket.objects.filter(
        conversation=conversation, first_response_at__isnull=True, status__in=["open", "pending"]
    ).select_related("contact"):
        first_response(ticket, at=at)


def delete_ticket(ticket: Ticket, *, by, request=None) -> None:
    from apps.core import audit

    audit.log(
        "ticket.deleted",
        request=request,
        actor=by,
        obj=ticket,
        company=ticket.company,
        changes={"code": ticket.code, "subject": ticket.subject},
    )
    tickets_changed(ticket)
    contact = ticket.contact
    ticket.delete()
    if contact is not None:
        push_to_company(contact.company_id, "crm.timeline.changed", {"id": str(contact.public_id)})


# --- Alerts ---------------------------------------------------------------------------------------
def _language(user: User) -> str:
    return user.language or getattr(user.company, "language", "") or settings.LANGUAGE_CODE


def _people_to_alert(ticket: Ticket) -> list[User]:
    if ticket.assigned_to_id and ticket.assigned_to.status == User.Status.ACTIVE:
        people = [ticket.assigned_to]
    elif ticket.team_id:
        people = list(ticket.team.members.filter(status=User.Status.ACTIVE))
    else:
        people = []
    from apps.inbox.services import users_with_perm

    managers = list(users_with_perm(ticket.company_id, "tickets.view_all"))
    seen, result = set(), []
    for person in [*people, *managers]:
        if person.pk not in seen:
            seen.add(person.pk)
            result.append(person)
    return result


def _notify_assignee(ticket: Ticket, by) -> None:
    user = ticket.assigned_to
    if user is None or (by is not None and user.pk == by.pk) or user.status != User.Status.ACTIVE:
        return
    from apps.notifications.services import notify

    with translation.override(_language(user)):
        notify(
            user,
            title=_("Ticket %(code)s is yours") % {"code": ticket.code},
            body=ticket.subject,
            link=reverse("app:ticket_detail", args=[ticket.public_id]),
            kind="ticket",
        )


def _alert(ticket: Ticket, *, breached: bool, which: str) -> None:
    from apps.notifications.services import notify

    link = reverse("app:ticket_detail", args=[ticket.public_id])
    for person in _people_to_alert(ticket):
        with translation.override(_language(person)):
            if breached and which == "first":
                title = _("SLA missed: %(code)s has no answer yet") % {"code": ticket.code}
            elif breached:
                title = _("SLA missed: %(code)s is not solved in time") % {"code": ticket.code}
            elif which == "first":
                title = _("%(code)s needs a first answer within 15 minutes") % {"code": ticket.code}
            else:
                title = _("%(code)s must be solved within 15 minutes") % {"code": ticket.code}
            notify(
                person,
                title=title,
                body=ticket.subject,
                link=link,
                kind="sla_breach" if breached else "sla_warning",
            )


def check_sla(now: dt.datetime | None = None) -> dict:
    """Warnings 15 minutes before and one breach alert when a due time passes."""
    now = now or timezone.now()
    counts = {"warned": 0, "breached": 0}
    base = Ticket.objects.select_related("company__settings", "assigned_to", "team", "contact")
    rules = [
        (
            "first",
            "first_response_due",
            "first_response_at",
            "first_response_warned",
            "first_response_breached",
            Q(status__in=[Ticket.Status.OPEN, Ticket.Status.PENDING]),
        ),
        (
            "resolve",
            "resolve_due",
            "resolved_at",
            "resolve_warned",
            "resolve_breached",
            Q(status=Ticket.Status.OPEN, sla_paused_at__isnull=True),
        ),
    ]
    for which, due, done, warned, breached, active in rules:
        for ticket in base.filter(
            active, **{f"{done}__isnull": True, f"{breached}": False, f"{due}__lte": now}
        )[:500]:
            if Ticket.objects.filter(pk=ticket.pk, **{breached: False}).update(
                **{breached: True, warned: True}
            ):
                setattr(ticket, breached, True)
                _event(ticket, None, "sla_breached", which=which)
                _alert(ticket, breached=True, which=which)
                tickets_changed(ticket)
                counts["breached"] += 1
        soon = base.filter(
            active,
            **{
                f"{done}__isnull": True,
                f"{warned}": False,
                f"{due}__gt": now,
                f"{due}__lte": now + WARN_BEFORE,
            },
        )[:500]
        for ticket in soon:
            if Ticket.objects.filter(pk=ticket.pk, **{warned: False}).update(**{warned: True}):
                _alert(ticket, breached=False, which=which)
                tickets_changed(ticket)
                counts["warned"] += 1
    return counts


# --- CSAT -----------------------------------------------------------------------------------------
def survey_url(survey: CsatSurvey) -> str:
    return f"{settings.SITE_URL}{reverse('public:csat', args=[survey.token])}"


def _question(company: Company) -> str:
    company_settings = getattr(company, "settings", None)
    text = (company_settings.csat_question or "").strip() if company_settings else ""
    return text or _("How did we do? Please rate our help:")


def send_survey(*, ticket: Ticket | None = None, conversation=None, agent=None) -> CsatSurvey | None:
    """Ask the customer to rate us: a link in the conversation, else by email (platform mail)."""
    company = ticket.company if ticket is not None else conversation.company
    company_settings = getattr(company, "settings", None)
    if company_settings is None:
        return None
    if ticket is not None and not company_settings.csat_on_tickets:
        return None
    if ticket is None and not company_settings.csat_on_conversations:
        return None
    conversation = conversation or (ticket.conversation if ticket is not None else None)
    contact = (ticket.contact if ticket is not None else None) or (
        conversation.contact if conversation else None
    )
    if contact is None:
        return None
    if conversation is not None:
        recent = CsatSurvey.objects.filter(
            conversation=conversation, created_at__gte=timezone.now() - dt.timedelta(hours=12)
        )
        if recent.exists():
            return None  # one question is enough (ticket and conversation resolved together)
    with translation.override(contact.language or company.language or settings.LANGUAGE_CODE):
        survey = CsatSurvey.objects.create(
            company=company, ticket=ticket, conversation=conversation, contact=contact, agent=agent
        )
        text = f"{_question(company)}\n{survey_url(survey)}"
        if conversation is not None and _can_reach(conversation):
            from apps.inbox.services import send_bot_message

            send_bot_message(conversation, text, payload={"csat": str(survey.public_id)})
            survey.sent_via = "conversation"
        elif contact.email:
            from apps.core.emails import queue_email

            queue_email(
                contact.email,
                "csat",
                {
                    "company": company.name,
                    "question": _question(company),
                    "url": survey_url(survey),
                    "code": ticket.code if ticket else "",
                },
                language=contact.language or company.language,
            )
            survey.sent_via = "email"
        else:
            survey.delete()
            return None
        survey.save(update_fields=["sent_via", "updated_at"])
    if conversation is not None:
        from apps.inbox.models import ConversationEvent
        from apps.inbox.services import add_event

        add_event(conversation, ConversationEvent.Kind.SURVEY, survey=str(survey.public_id))
    return survey


def _can_reach(conversation) -> bool:
    from apps.channels.adapters import get_adapter

    channel = conversation.channel_account
    if channel.status == channel.Status.DISABLED:
        return False
    if channel.type == "webchat" and conversation.visitor_id is None:
        return False
    return get_adapter(channel).can_send_free_text(conversation)


def answer_survey(survey: CsatSurvey, *, rating: int, comment: str = "") -> CsatSurvey:
    rating = max(1, min(5, int(rating)))
    survey.rating = rating
    survey.comment = (comment or "").strip()[:2000]
    survey.answered_at = timezone.now()
    survey.save(update_fields=["rating", "comment", "answered_at", "updated_at"])
    if survey.ticket_id:
        Ticket.objects.filter(pk=survey.ticket_id).update(csat_rating=rating)
        ticket = survey.ticket
        ticket.csat_rating = rating
        _event(ticket, None, "csat", rating=rating, comment=survey.comment[:200])
        tickets_changed(ticket)
    if survey.conversation_id:
        from apps.inbox.services import conversation_changed

        conversation_changed(survey.conversation, "survey")
    if survey.agent_id and survey.agent.status == User.Status.ACTIVE:
        from apps.notifications.services import notify

        with translation.override(_language(survey.agent)):
            notify(
                survey.agent,
                title=_("%(name)s rated your help %(stars)s")
                % {
                    "name": survey.contact.full_name if survey.contact else _("A customer"),
                    "stars": "★" * rating + "☆" * (5 - rating),
                },
                body=survey.comment[:200],
                link=reverse("app:ticket_detail", args=[survey.ticket.public_id]) if survey.ticket_id else "",
                kind="csat",
            )
    return survey
