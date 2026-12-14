"""CRM business logic: contacts, accounts, merging, tasks, reminders and the timeline.
(Imports and exports are in apps/crm/imports.py and apps/crm/exports.py.)

Live updates (to the company's open pages):
  crm.contacts.changed {id | ids}  contact lists and contact pages
  crm.accounts.changed {id}        account lists and account pages
  crm.tasks.changed {id, contact}  task lists, contact pages, the dashboard
  crm.timeline.changed {id}        the timeline of that contact / account / deal / ticket (its public_id)
"""

import datetime as dt
from collections.abc import Iterable

import phonenumbers
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Count, Q, QuerySet
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.accounts.models import User
from apps.companies.models import Company
from apps.core import audit
from apps.core.realtime import push_to_company

from .models import Account, Activity, Contact, Tag, Task


# --- Live updates ---------------------------------------------------------------------------------
def contacts_changed(company_id: int, contacts: Iterable[Contact] = (), *, what: str = "") -> None:
    ids = [str(c.public_id) for c in contacts]
    data = {"what": what}
    if len(ids) == 1:
        data["id"] = ids[0]
    elif ids and len(ids) <= 200:
        data["ids"] = ids
    push_to_company(company_id, "crm.contacts.changed", data)


def accounts_changed(account: Account) -> None:
    push_to_company(account.company_id, "crm.accounts.changed", {"id": str(account.public_id)})


def tasks_changed(task: Task) -> None:
    data = {"id": str(task.public_id)}
    if task.contact_id:
        data["contact"] = str(task.contact.public_id)
    push_to_company(task.company_id, "crm.tasks.changed", data)
    for record in (task.contact, task.account):
        if record is not None:  # their pages show the task list and the timeline
            push_to_company(task.company_id, "crm.timeline.changed", {"id": str(record.public_id)})


def timeline_changed(activity: Activity) -> None:
    for record in (activity.contact, activity.account, activity.deal, activity.ticket):
        if record is not None:
            push_to_company(activity.company_id, "crm.timeline.changed", {"id": str(record.public_id)})


# --- Phone numbers and emails ---------------------------------------------------------------------
def company_region(company: Company) -> str:
    code = getattr(getattr(company, "settings", None), "default_country_code", "") or "880"
    try:
        return phonenumbers.region_code_for_country_code(int(code)) or company.country or "BD"
    except ValueError:
        return company.country or "BD"


def normalize_phone(raw: str, region: str) -> str:
    """E.164 (+8801712345678), "" for empty input. Raises ValueError for a number that cannot be right."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if raw.startswith("00"):
        raw = "+" + raw[2:]
    try:
        number = phonenumbers.parse(raw, region)
    except phonenumbers.NumberParseException as exc:
        raise ValueError("invalid phone") from exc
    if not phonenumbers.is_possible_number(number):
        raise ValueError("invalid phone")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def normalize_email(raw: str) -> str:
    """Lower-case email, "" for empty input. Raises ValueError for an invalid one."""
    value = (raw or "").strip().lower()
    if not value:
        return ""
    try:
        validate_email(value)
    except ValidationError as exc:
        raise ValueError("invalid email") from exc
    return value


def phone_search_digits(term: str) -> str:
    """Digits to look for inside stored E.164 numbers ("01712-345" -> "1712345")."""
    return "".join(ch for ch in term if ch.isdigit()).lstrip("0")


# --- Limits ---------------------------------------------------------------------------------------
def contacts_used(company: Company) -> int:
    return Contact.objects.for_company(company).alive().count()


def contact_room(company: Company) -> int:
    """How many more contacts the plan allows."""
    return max(0, company.limit("max_contacts") - contacts_used(company))


def check_contact_room(company: Company, wanted: int = 1) -> None:
    if contact_room(company) < wanted:
        from apps.billing.limits import LimitReached, with_hint

        raise LimitReached(
            with_hint(
                _("Your plan allows %(limit)s contacts and they are all used.")
                % {"limit": company.limit("max_contacts")}
            )
        )


# --- Activities -----------------------------------------------------------------------------------
def add_activity(
    company: Company,
    *,
    kind: str,
    body: str = "",
    contact: Contact | None = None,
    account: Account | None = None,
    task: Task | None = None,
    deal=None,
    ticket=None,
    user: User | None = None,
    data: dict | None = None,
    happened_at: dt.datetime | None = None,
) -> Activity:
    activity = Activity.objects.create(
        company=company,
        kind=kind,
        body=body,
        contact=contact,
        account=account,
        task=task,
        deal=deal,
        ticket=ticket,
        user=user,
        data=data or {},
        happened_at=happened_at or timezone.now(),
    )
    contacted = kind in (Activity.Kind.CALL, Activity.Kind.MEETING, Activity.Kind.EMAIL)
    if (
        contact is not None
        and contacted
        and (contact.last_contacted_at is None or activity.happened_at > contact.last_contacted_at)
    ):
        Contact.objects.filter(pk=contact.pk).update(last_contacted_at=activity.happened_at)
    timeline_changed(activity)
    return activity


def system_event(
    company, *, contact=None, account=None, deal=None, ticket=None, user=None, event: str, **data
) -> Activity:
    """A timeline line the system writes ("Contact created", "Stage changed", ...).
    `event` is a code; templates/crm/_activity.html turns it into text in the reader's language."""
    return add_activity(
        company,
        kind=Activity.Kind.SYSTEM,
        contact=contact,
        account=account,
        deal=deal,
        ticket=ticket,
        user=user,
        data={"event": event, **data},
    )


# --- Contacts -------------------------------------------------------------------------------------
CONTACT_FIELDS = ("full_name", "mobile", "email", "account", "owner", "lifecycle_stage", "source", "language")


def create_contact(
    company: Company, *, data: dict, tags=(), by: User | None, source: str = Contact.Source.MANUAL
) -> Contact:
    """`data` is cleaned form data (mobile already E.164). Checks the plan's contact limit."""
    with transaction.atomic():
        Company.objects.select_for_update().filter(pk=company.pk).first()
        check_contact_room(company)
        contact = Contact.objects.create(
            company=company,
            created_by=by,
            source=data.get("source") or source,
            **{k: data[k] for k in CONTACT_FIELDS if k in data and k != "source"},
            custom_fields=data.get("custom_fields") or {},
        )
        contact.tags.set([t for t in tags if t.company_id == company.pk])
        system_event(company, contact=contact, user=by, event="contact_created")
        if contact.account_id:
            accounts_changed(contact.account)
    contacts_changed(company.pk, [contact], what="created")
    from apps.automation import engine

    engine.run("contact_created", company, contact=contact)
    from apps.api import events

    events.contact_created(contact)
    return contact


def update_contact(contact: Contact, *, data: dict, tags=None, by: User | None) -> list[str]:
    """Save changes; stage and owner changes are written on the timeline. Returns changed fields."""
    changed = []
    before_stage, before_owner = contact.lifecycle_stage, contact.owner
    before_account = contact.account
    with transaction.atomic():
        for field in CONTACT_FIELDS:
            if field in data and getattr(contact, field) != data[field]:
                setattr(contact, field, data[field])
                changed.append(field)
        if "custom_fields" in data and contact.custom_fields != data["custom_fields"]:
            contact.custom_fields = data["custom_fields"]
            changed.append("custom_fields")
        if changed:
            contact.save()
        if tags is not None:
            new_tags = {t.pk for t in tags if t.company_id == contact.company_id}
            if new_tags != set(contact.tags.values_list("pk", flat=True)):
                contact.tags.set(list(new_tags))
                changed.append("tags")
        if "lifecycle_stage" in changed:
            system_event(
                contact.company,
                contact=contact,
                user=by,
                event="stage_changed",
                old=before_stage,
                new=contact.lifecycle_stage,
            )
        if "owner" in changed:
            system_event(
                contact.company,
                contact=contact,
                user=by,
                event="owner_changed",
                old=before_owner.full_name if before_owner else "",
                new=contact.owner.full_name if contact.owner else "",
            )
        for account in {before_account, contact.account} - {None}:
            if "account" in changed:
                accounts_changed(account)
    if changed:
        contacts_changed(contact.company_id, [contact], what="updated")
        from apps.api import events

        events.contact_updated(contact, changed)
    return changed


def delete_contacts(company: Company, queryset: QuerySet, *, by: User, request=None) -> int:
    """Soft delete: the contacts leave every list; their history is kept."""
    contacts = list(queryset.filter(company=company, deleted_at__isnull=True).only("pk", "public_id"))
    if not contacts:
        return 0
    Contact.objects.filter(pk__in=[c.pk for c in contacts]).update(deleted_at=timezone.now())
    audit.log(
        "contacts.deleted",
        request=request,
        actor=by,
        company=company,
        changes={"count": len(contacts), "ids": [str(c.public_id) for c in contacts[:50]]},
    )
    contacts_changed(company.pk, contacts if len(contacts) <= 200 else (), what="deleted")
    return len(contacts)


def bulk_tag(company: Company, queryset: QuerySet, tags, *, remove: bool = False) -> int:
    contact_ids = list(queryset.filter(company=company).values_list("pk", flat=True))
    tag_ids = [t.pk for t in tags if t.company_id == company.pk]
    through = Contact.tags.through
    if remove:
        through.objects.filter(contact_id__in=contact_ids, tag_id__in=tag_ids).delete()
    else:
        through.objects.bulk_create(
            [through(contact_id=c, tag_id=t) for c in contact_ids for t in tag_ids],
            ignore_conflicts=True,
            batch_size=2000,
        )
    contacts_changed(company.pk, what="tags")
    return len(contact_ids)


def bulk_update(company: Company, queryset: QuerySet, **values) -> int:
    """Set the owner or stage of many contacts at once."""
    allowed = {k: v for k, v in values.items() if k in ("owner", "lifecycle_stage")}
    count = queryset.filter(company=company).update(**allowed, updated_at=timezone.now())
    contacts_changed(company.pk, what="bulk")
    return count


def merge_contacts(primary: Contact, others: list[Contact], *, by: User, request=None) -> Contact:
    """Fold duplicates into `primary`: identities, tasks, activities and tags move over, empty
    details are filled from the others, and the others are deleted (kept as merged)."""
    others = [
        o for o in others if o.pk != primary.pk and o.company_id == primary.company_id and not o.is_deleted
    ]
    if not others:
        raise ValidationError(_("Choose at least one other contact to merge."))
    other_ids = [o.pk for o in others]
    with transaction.atomic():
        for other in others:
            for field in ("mobile", "email", "account_id", "owner_id", "language"):
                if not getattr(primary, field) and getattr(other, field):
                    setattr(primary, field, getattr(other, field))
            for key, value in (other.custom_fields or {}).items():
                if value not in (None, "") and primary.custom_fields.get(key) in (None, ""):
                    primary.custom_fields[key] = value
            primary.opted_out = sorted(set(primary.opted_out or []) | set(other.opted_out or []))
            if other.last_contacted_at and (
                primary.last_contacted_at is None or other.last_contacted_at > primary.last_contacted_at
            ):
                primary.last_contacted_at = other.last_contacted_at
        primary.save()
        tag_ids = set(
            Contact.tags.through.objects.filter(contact_id__in=other_ids).values_list("tag_id", flat=True)
        )
        if tag_ids:
            primary.tags.add(*tag_ids)
        from .models import ContactIdentity

        ContactIdentity.objects.filter(contact_id__in=other_ids).update(contact=primary)
        Task.objects.filter(contact_id__in=other_ids).update(contact=primary)
        Activity.objects.filter(contact_id__in=other_ids).update(contact=primary)
        Contact.objects.filter(pk__in=other_ids).update(deleted_at=timezone.now(), merged_into=primary)
        system_event(
            primary.company,
            contact=primary,
            user=by,
            event="merged",
            names=[o.full_name for o in others],
        )
        audit.log(
            "contacts.merged",
            request=request,
            actor=by,
            obj=primary,
            changes={"into": str(primary.public_id), "merged": [str(o.public_id) for o in others]},
        )
    contacts_changed(primary.company_id, [primary, *others], what="merged")
    return primary


def duplicate_groups(company: Company, limit: int = 100) -> list[dict]:
    """Contacts that share a mobile number or an email, biggest groups first."""
    alive = Contact.objects.for_company(company).alive()
    groups = []
    for field in ("mobile", "email"):
        values = (
            alive.exclude(**{field: ""})
            .values(field)
            .annotate(n=Count("id"))
            .filter(n__gt=1)
            .order_by("-n", field)[:limit]
        )
        for row in values:
            groups.append({"field": field, "value": row[field], "count": row["n"]})
    groups.sort(key=lambda g: (-g["count"], g["value"]))
    groups = groups[:limit]
    if not groups:
        return []
    by_mobile = {g["value"] for g in groups if g["field"] == "mobile"}
    by_email = {g["value"] for g in groups if g["field"] == "email"}
    members = (
        alive.filter(Q(mobile__in=by_mobile) | Q(email__in=by_email))
        .select_related("owner", "account")
        .order_by("created_at")
    )
    for group in groups:
        group["contacts"] = [c for c in members if getattr(c, group["field"]) == group["value"]]
    return groups


def duplicates_count(company: Company) -> int:
    alive = Contact.objects.for_company(company).alive()
    total = 0
    for field in ("mobile", "email"):
        total += alive.exclude(**{field: ""}).values(field).annotate(n=Count("id")).filter(n__gt=1).count()
    return total


# --- Accounts -------------------------------------------------------------------------------------
def delete_account(account: Account, *, by: User, request=None) -> None:
    """The account goes; its contacts stay (without an account). Its own tasks and timeline go too."""
    contact_ids = list(account.contacts.values_list("public_id", flat=True))
    audit.log("account.deleted", request=request, actor=by, obj=account, changes={"name": account.name})
    company_id = account.company_id
    account.delete()
    push_to_company(company_id, "crm.accounts.changed", {})
    if contact_ids:
        push_to_company(company_id, "crm.contacts.changed", {"what": "account"})


# --- Tasks ----------------------------------------------------------------------------------------
def _notify_assignee(task: Task, by: User | None) -> None:
    from apps.core.emails import queue_email
    from apps.notifications.services import notify

    user = task.assigned_to
    if user is None or (by is not None and user.pk == by.pk) or user.status != User.Status.ACTIVE:
        return
    link = reverse("app:task_detail", args=[task.public_id])
    notify(
        user,
        title=_("New task: %(title)s") % {"title": task.title},
        body=_("From %(name)s") % {"name": by.full_name} if by else "",
        link=link,
        kind="task",
    )
    if user.wants("email_task_assigned"):
        queue_email(
            user.email, "task", _task_email_context(task, user, assigned_by=by), language=_language(user)
        )


def _language(user: User) -> str | None:
    return user.language or (user.company.language if user.company_id else None)


def _task_email_context(
    task: Task, user: User, *, assigned_by: User | None = None, reminder: bool = False
) -> dict:
    from django.conf import settings

    return {
        "full_name": user.full_name,
        "title": task.title,
        "description": task.description,
        "due": timezone.localtime(task.due_at, _zone(user)).strftime("%d %b %Y %H:%M") if task.due_at else "",
        "contact": task.contact.full_name if task.contact_id else "",
        "assigned_by": assigned_by.full_name if assigned_by else "",
        "reminder": reminder,
        "task_url": f"{settings.SITE_URL}{reverse('app:task_detail', args=[task.public_id])}",
    }


def _zone(user: User):
    import zoneinfo

    name = user.timezone or (user.company.timezone if user.company_id else "") or "Asia/Dhaka"
    try:
        return zoneinfo.ZoneInfo(name)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return zoneinfo.ZoneInfo("Asia/Dhaka")


def create_task(company: Company, *, data: dict, by: User | None) -> Task:
    with transaction.atomic():
        task = Task.objects.create(company=company, created_by=by, **data)
        if task.contact_id or task.account_id:
            add_activity(
                company,
                kind=Activity.Kind.TASK,
                contact=task.contact,
                account=task.account,
                task=task,
                user=by,
                data={"event": "task_created", "title": task.title},
            )
        _notify_assignee(task, by)
        tasks_changed(task)
    return task


def update_task(task: Task, *, data: dict, by: User | None) -> list[str]:
    before_assignee = task.assigned_to_id
    changed = [f for f, v in data.items() if getattr(task, f) != v]
    if not changed:
        return []
    with transaction.atomic():
        for field in changed:
            setattr(task, field, data[field])
        if "remind_at" in changed:
            task.reminded_at = None  # a new reminder time fires again
        task.save()
        if task.assigned_to_id != before_assignee:
            _notify_assignee(task, by)
        tasks_changed(task)
    return changed


def set_task_done(task: Task, done: bool, *, by: User | None) -> Task:
    if (task.status == Task.Status.DONE) == done:
        return task
    with transaction.atomic():
        task.status = Task.Status.DONE if done else Task.Status.OPEN
        task.completed_at = timezone.now() if done else None
        task.completed_by = by if done else None
        task.save(update_fields=["status", "completed_at", "completed_by", "updated_at"])
        if task.contact_id or task.account_id:
            add_activity(
                task.company,
                kind=Activity.Kind.TASK,
                contact=task.contact,
                account=task.account,
                task=task,
                user=by,
                data={"event": "task_done" if done else "task_reopened", "title": task.title},
            )
        tasks_changed(task)
    return task


def delete_task(task: Task, *, by: User | None) -> None:
    contact, account = task.contact, task.account
    company_id = task.company_id
    public_id = str(task.public_id)
    task.delete()
    data = {"id": public_id}
    if contact is not None:
        data["contact"] = str(contact.public_id)
    for record in (contact, account):
        if record is not None:
            push_to_company(company_id, "crm.timeline.changed", {"id": str(record.public_id)})
    push_to_company(company_id, "crm.tasks.changed", data)


def visible_tasks(user: User, company: Company) -> QuerySet:
    """Everyone sees tasks given to them or made by them; tasks.view_all sees every task."""
    tasks = Task.objects.for_company(company)
    if user.can("tasks.view_all"):
        return tasks
    return tasks.filter(Q(assigned_to=user) | Q(created_by=user))


def send_due_reminders(now: dt.datetime | None = None) -> int:
    """Every minute (Celery beat): the bell (and an email if the person wants it) for each open
    task whose reminder time has come. Each reminder fires once."""
    from apps.core.emails import queue_email
    from apps.notifications.services import notify

    now = now or timezone.now()
    due = (
        Task.objects.filter(
            status=Task.Status.OPEN, reminded_at__isnull=True, remind_at__lte=now, assigned_to__isnull=False
        )
        .select_related("assigned_to", "assigned_to__company", "contact")
        .order_by("remind_at")[:500]
    )
    sent = 0
    for task in due:
        with transaction.atomic():
            claimed = Task.objects.filter(pk=task.pk, reminded_at__isnull=True).update(reminded_at=now)
            if not claimed:
                continue  # another worker took it
            user = task.assigned_to
            if user.status != User.Status.ACTIVE:
                continue
            notify(
                user,
                title=_("Reminder: %(title)s") % {"title": task.title},
                body=task.contact.full_name if task.contact_id else "",
                link=reverse("app:task_detail", args=[task.public_id]),
                kind="reminder",
            )
            if user.wants("email_task_reminder"):
                queue_email(
                    user.email,
                    "task",
                    _task_email_context(task, user, reminder=True),
                    language=_language(user),
                )
            sent += 1
    return sent


# --- When a user leaves ---------------------------------------------------------------------------
def reassign_work(user: User, to_user: User | None, *, by: User | None = None) -> dict:
    """Hand a deactivated user's open tasks and owned contacts/accounts to `to_user` (or nobody)."""
    tasks = Task.objects.filter(company_id=user.company_id, assigned_to=user, status=Task.Status.OPEN)
    contacts = Contact.objects.filter(company_id=user.company_id, owner=user, deleted_at__isnull=True)
    accounts = Account.objects.filter(company_id=user.company_id, owner=user)
    moved = {
        "tasks": tasks.update(assigned_to=to_user, reminded_at=None),
        "contacts": contacts.update(owner=to_user),
        "accounts": accounts.update(owner=to_user),
    }
    if moved["tasks"]:
        push_to_company(user.company_id, "crm.tasks.changed", {})
    if moved["contacts"]:
        push_to_company(user.company_id, "crm.contacts.changed", {"what": "owner"})
    if moved["accounts"]:
        push_to_company(user.company_id, "crm.accounts.changed", {})
    return moved


# --- Tags -----------------------------------------------------------------------------------------
def tags_by_name(company: Company, names: Iterable[str], *, create: bool = True) -> list[Tag]:
    """Find tags by name (case-insensitive), creating missing ones."""
    wanted = {}
    for name in names:
        clean = " ".join(str(name).split())[:60]
        if clean:
            wanted.setdefault(clean.lower(), clean)
    if not wanted:
        return []
    found = {t.name.lower(): t for t in Tag.objects.for_company(company)}
    result = []
    for key, name in wanted.items():
        tag = found.get(key)
        if tag is None and create:
            tag, _created = Tag.objects.get_or_create(company=company, name=name)
            found[key] = tag
        if tag is not None:
            result.append(tag)
    return result
