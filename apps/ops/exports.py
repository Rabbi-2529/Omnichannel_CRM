"""A company's whole data in one zip: what an owner downloads to keep, or to move elsewhere, and
what root offers before a company is closed (its data is removed some days later).

    contacts.csv, contact_channels.csv, accounts.csv, tasks.csv, timeline.csv, deals.csv,
    tickets.csv, conversations.csv, messages.jsonl, users.csv, company.json, README.txt
    files/...   attachments of messages (unless left out)

CSV files are UTF-8 with a BOM, so Excel shows Bangla correctly. Ids are the same as in the CRM's
addresses and the API. Not included: passwords, channel tokens, API keys, webhook secrets.
Everything is streamed into the zip, so a large company never needs much memory.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import shutil
import tempfile
import zipfile
from datetime import timedelta

from django.core.files import File
from django.db import transaction
from django.utils import timezone

from apps.core.realtime import push_to_company, push_to_root

from .models import DataExport

log = logging.getLogger(__name__)

KEEP_DAYS = 7
BOM = "﻿"


def _iso(value) -> str:
    return value.isoformat() if value else ""


def _email(user) -> str:
    return user.email if user else ""


class _Csv:
    """Writes rows straight into a zip member."""

    def __init__(self, archive: zipfile.ZipFile, name: str, header: list[str]):
        self.raw = archive.open(name, "w", force_zip64=True)
        self.text = io.TextIOWrapper(self.raw, encoding="utf-8", newline="")
        self.text.write(BOM)
        self.writer = csv.writer(self.text)
        self.writer.writerow(header)
        self.count = 0

    def row(self, values) -> None:
        self.writer.writerow(["" if v is None else v for v in values])
        self.count += 1

    def close(self) -> int:
        self.text.flush()
        self.text.detach()
        self.raw.close()
        return self.count


def _users(archive, company) -> int:
    out = _Csv(
        archive, "users.csv", ["id", "name", "email", "mobile", "role", "owner", "status", "teams", "joined"]
    )
    for user in company.users.select_related("role").prefetch_related("teams").order_by("date_joined"):
        teams = "; ".join(sorted(t.name for t in user.teams.all()))
        role = user.role.name if user.role else ""
        out.row(
            [
                user.public_id,
                user.full_name,
                user.email,
                user.mobile,
                role,
                user.is_owner,
                user.status,
                teams,
                _iso(user.date_joined),
            ]
        )
    return out.close()


def _contacts(archive, company) -> tuple[int, int]:
    from apps.crm.models import Contact, ContactIdentity

    out = _Csv(
        archive,
        "contacts.csv",
        [
            "id",
            "name",
            "mobile",
            "email",
            "account",
            "owner",
            "lifecycle_stage",
            "source",
            "language",
            "tags",
            "custom_fields",
            "opted_out",
            "last_contacted_at",
            "created_at",
            "updated_at",
        ],
    )
    contacts = (
        Contact.objects.filter(company=company)
        .alive()
        .select_related("account", "owner")
        .prefetch_related("tags")
        .order_by("pk")
    )
    for c in contacts.iterator(chunk_size=500):
        out.row(
            [
                c.public_id,
                c.full_name,
                c.mobile,
                c.email,
                c.account.name if c.account else "",
                _email(c.owner),
                c.lifecycle_stage,
                c.source,
                c.language,
                "; ".join(sorted(t.name for t in c.tags.all())),
                json.dumps(c.custom_fields or {}, ensure_ascii=False),
                json.dumps(c.opted_out or {}, ensure_ascii=False),
                _iso(c.last_contacted_at),
                _iso(c.created_at),
                _iso(c.updated_at),
            ]
        )
    contacts_count = out.close()
    out = _Csv(archive, "contact_channels.csv", ["contact", "channel", "address", "display_name"])
    identities = ContactIdentity.objects.filter(
        company=company, contact__deleted_at__isnull=True
    ).select_related("contact")
    for i in identities.order_by("pk").iterator(chunk_size=1000):
        out.row([i.contact.public_id, i.channel_type, i.external_id, i.display_name])
    return contacts_count, out.close()


def _accounts(archive, company) -> int:
    from apps.crm.models import Account

    out = _Csv(
        archive,
        "accounts.csv",
        [
            "id",
            "name",
            "industry",
            "website",
            "phone",
            "email",
            "address",
            "owner",
            "custom_fields",
            "created_at",
        ],
    )
    for a in (
        Account.objects.filter(company=company)
        .select_related("owner")
        .order_by("pk")
        .iterator(chunk_size=500)
    ):
        out.row(
            [
                a.public_id,
                a.name,
                a.industry,
                a.website,
                a.phone,
                a.email,
                a.address,
                _email(a.owner),
                json.dumps(a.custom_fields or {}, ensure_ascii=False),
                _iso(a.created_at),
            ]
        )
    return out.close()


def _tasks(archive, company) -> int:
    from apps.crm.models import Task

    out = _Csv(
        archive,
        "tasks.csv",
        [
            "id",
            "title",
            "description",
            "status",
            "priority",
            "due_at",
            "assigned_to",
            "contact",
            "account",
            "completed_at",
            "created_at",
        ],
    )
    tasks = (
        Task.objects.filter(company=company)
        .select_related("assigned_to", "contact", "account")
        .order_by("pk")
    )
    for t in tasks.iterator(chunk_size=500):
        out.row(
            [
                t.public_id,
                t.title,
                t.description,
                t.status,
                t.priority,
                _iso(t.due_at),
                _email(t.assigned_to),
                t.contact.public_id if t.contact else "",
                t.account.name if t.account else "",
                _iso(t.completed_at),
                _iso(t.created_at),
            ]
        )
    return out.close()


def _timeline(archive, company) -> int:
    from apps.crm.models import Activity

    out = _Csv(archive, "timeline.csv", ["happened_at", "kind", "text", "by", "contact", "account"])
    rows = (
        Activity.objects.filter(company=company).select_related("user", "contact", "account").order_by("pk")
    )
    for a in rows.iterator(chunk_size=1000):
        out.row(
            [
                _iso(a.happened_at),
                a.kind,
                a.body,
                _email(a.user),
                a.contact.public_id if a.contact else "",
                a.account.name if a.account else "",
            ]
        )
    return out.close()


def _deals(archive, company) -> int:
    from apps.sales.models import Deal

    out = _Csv(
        archive,
        "deals.csv",
        [
            "id",
            "title",
            "pipeline",
            "stage",
            "status",
            "value",
            "currency",
            "contact",
            "account",
            "owner",
            "expected_close",
            "closed_at",
            "lost_reason",
            "description",
            "created_at",
        ],
    )
    deals = (
        Deal.objects.filter(company=company)
        .select_related("pipeline", "stage", "contact", "account", "owner")
        .order_by("pk")
    )
    for d in deals.iterator(chunk_size=500):
        out.row(
            [
                d.public_id,
                d.title,
                d.pipeline.name,
                d.stage.name,
                d.status,
                d.value,
                d.currency,
                d.contact.public_id if d.contact else "",
                d.account.name if d.account else "",
                _email(d.owner),
                d.expected_close.isoformat() if d.expected_close else "",
                _iso(d.closed_at),
                d.lost_reason,
                d.description,
                _iso(d.created_at),
            ]
        )
    return out.close()


def _tickets(archive, company) -> int:
    from apps.tickets.models import Ticket

    out = _Csv(
        archive,
        "tickets.csv",
        [
            "number",
            "id",
            "subject",
            "description",
            "status",
            "priority",
            "category",
            "source",
            "contact",
            "assigned_to",
            "team",
            "created_at",
            "first_response_at",
            "resolved_at",
            "closed_at",
            "rating",
        ],
    )
    tickets = (
        Ticket.objects.filter(company=company)
        .select_related("category", "contact", "assigned_to", "team")
        .order_by("pk")
    )
    for t in tickets.iterator(chunk_size=500):
        out.row(
            [
                t.number,
                t.public_id,
                t.subject,
                t.description,
                t.status,
                t.priority,
                t.category.name if t.category else "",
                t.source,
                t.contact.public_id if t.contact else "",
                _email(t.assigned_to),
                t.team.name if t.team else "",
                _iso(t.created_at),
                _iso(t.first_response_at),
                _iso(t.resolved_at),
                _iso(t.closed_at),
                t.csat_rating or "",
            ]
        )
    return out.close()


def _conversations(archive, company, include_files: bool) -> dict:
    from apps.inbox.models import Attachment, Conversation, Message

    out = _Csv(
        archive,
        "conversations.csv",
        [
            "id",
            "channel",
            "channel_type",
            "contact",
            "status",
            "assigned_to",
            "team",
            "subject",
            "created_at",
            "last_message_at",
            "resolved_at",
        ],
    )
    conversations = (
        Conversation.objects.filter(company=company)
        .select_related("channel_account", "contact", "assigned_to", "team")
        .order_by("pk")
    )
    for c in conversations.iterator(chunk_size=500):
        out.row(
            [
                c.public_id,
                c.channel_account.name,
                c.channel_account.type,
                c.contact.public_id if c.contact else "",
                c.status,
                _email(c.assigned_to),
                c.team.name if c.team else "",
                c.subject,
                _iso(c.created_at),
                _iso(c.last_message_at),
                _iso(c.resolved_at),
            ]
        )
    counts = {"conversations": out.close(), "messages": 0, "files": 0, "file_bytes": 0}

    files: dict[int, list[dict]] = {}
    for a in (
        Attachment.objects.filter(company=company)
        .select_related("message__conversation")
        .order_by("pk")
        .iterator(chunk_size=500)
    ):
        entry = {"name": a.original_name, "type": a.mime_type, "size": a.size}
        if include_files and a.file:
            path = f"files/{a.message.conversation.public_id}/{a.public_id}-{a.original_name}"[-200:]
            try:
                with a.file.open("rb") as source, archive.open(path, "w", force_zip64=True) as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
                entry["path"] = path
                counts["files"] += 1
                counts["file_bytes"] += a.size
            except OSError:
                entry["missing"] = True
        files.setdefault(a.message_id, []).append(entry)

    raw = archive.open("messages.jsonl", "w", force_zip64=True)
    text = io.TextIOWrapper(raw, encoding="utf-8", newline="\n")
    messages = (
        Message.objects.filter(company=company).select_related("conversation", "sender_user").order_by("pk")
    )
    for m in messages.iterator(chunk_size=1000):
        text.write(
            json.dumps(
                {
                    "id": str(m.public_id),
                    "conversation": str(m.conversation.public_id),
                    "direction": m.direction,
                    "sender": m.sender_type,
                    "agent": _email(m.sender_user),
                    "kind": m.kind,
                    "text": m.body,
                    "status": m.status,
                    "created_at": _iso(m.created_at),
                    "sent_at": _iso(m.sent_at),
                    "delivered_at": _iso(m.delivered_at),
                    "read_at": _iso(m.read_at),
                    "files": files.get(m.pk, []),
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        counts["messages"] += 1
    text.flush()
    text.detach()
    raw.close()
    return counts


README = """Data of {company}, made {when} by {brand}.

contacts.csv          contacts (deleted ones are not included)
contact_channels.csv  each contact's numbers, emails and chat accounts per channel
accounts.csv          companies your contacts work for
tasks.csv             tasks
timeline.csv          the timeline of contacts and accounts
deals.csv             deals with their pipeline and stage
tickets.csv           helpdesk tickets
conversations.csv     inbox conversations
messages.jsonl        every message, one JSON object per line ("files" lists its attachments)
files/                the attachments, one folder per conversation{files_note}
users.csv             your users, their roles and teams
company.json          the company's profile and plan

Not included: passwords, channel tokens, API keys and webhook secrets.
Files are UTF-8; open the CSV files in Excel or Google Sheets. Times are in UTC (ISO 8601).
"""


def build(export: DataExport) -> DataExport:
    """Makes the zip (in a temporary file), then stores it privately for KEEP_DAYS days."""
    from apps.core.platform import brand_name

    company = export.company
    started = timezone.now()
    DataExport.objects.filter(pk=export.pk).update(status=DataExport.Status.RUNNING, started_at=started)
    with tempfile.TemporaryFile() as tmp:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            counts = {}
            counts["contacts"], counts["contact_channels"] = _contacts(archive, company)
            counts["accounts"] = _accounts(archive, company)
            counts["tasks"] = _tasks(archive, company)
            counts["timeline"] = _timeline(archive, company)
            counts["deals"] = _deals(archive, company)
            counts["tickets"] = _tickets(archive, company)
            counts.update(_conversations(archive, company, export.include_files))
            counts["users"] = _users(archive, company)
            archive.writestr(
                "company.json",
                json.dumps(
                    {
                        "id": str(company.public_id),
                        "name": company.name,
                        "email": company.email,
                        "phone": company.phone,
                        "address": getattr(company, "address", ""),
                        "timezone": company.timezone,
                        "language": company.language,
                        "plan": company.plan.name,
                        "status": company.status,
                        "created_at": _iso(company.created_at),
                        "exported_at": _iso(started),
                        "counts": counts,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            archive.writestr(
                "README.txt",
                README.format(
                    company=company.name,
                    when=started.strftime("%Y-%m-%d %H:%M UTC"),
                    brand=brand_name(),
                    files_note="" if export.include_files else " (left out of this export)",
                ),
            )
        size = tmp.tell()
        tmp.seek(0)
        export.file.save(f"{export.public_id}.zip", File(tmp), save=False)
    export.status = DataExport.Status.READY
    export.size = size
    export.counts = counts
    export.finished_at = timezone.now()
    export.expires_at = export.finished_at + timedelta(days=KEEP_DAYS)
    export.save(update_fields=["file", "status", "size", "counts", "finished_at", "expires_at", "updated_at"])
    return export


def run(export_id: int) -> str:
    export = DataExport.objects.select_related("company__plan", "requested_by").filter(pk=export_id).first()
    if export is None or export.status not in (DataExport.Status.QUEUED, DataExport.Status.RUNNING):
        return "skip"
    try:
        build(export)
    except Exception as exc:  # recorded and shown; the person can ask again
        log.exception("data export %s failed", export_id)
        DataExport.objects.filter(pk=export.pk).update(
            status=DataExport.Status.FAILED, error=str(exc)[:300], finished_at=timezone.now()
        )
        export.refresh_from_db()
    _tell(export)
    return export.status


def _push(export: DataExport) -> None:
    """Pages showing exports (the company's Your data page, root's company page) refresh."""
    push_to_root("root.companies.changed", {"id": str(export.company.public_id), "what": "export"})
    push_to_company(export.company_id, "ops.export", {"id": str(export.public_id), "status": export.status})


def _tell(export: DataExport) -> None:
    from django.urls import reverse
    from django.utils.translation import gettext as _
    from django.utils.translation import override

    from apps.notifications.services import notify

    _push(export)
    person = export.requested_by
    if person is not None:
        link = (
            reverse("root:company_detail", args=[export.company.public_id])
            if export.by_root
            else reverse("app:settings_data")
        )
        with override(person.language or None):
            if export.status == DataExport.Status.READY:
                notify(
                    person,
                    title=_("The data export of %(company)s is ready") % {"company": export.company.name},
                    body=_("Download it within %(days)s days.") % {"days": KEEP_DAYS},
                    link=link,
                    kind="export",
                )
            else:
                notify(
                    person,
                    title=_("The data export of %(company)s failed") % {"company": export.company.name},
                    body=_("Try again; if it fails again, tell the platform team."),
                    link=link,
                    kind="export",
                )


class ExportBusy(Exception):
    pass


def request_export(company, *, by, by_root: bool = False, include_files: bool = True) -> DataExport:
    """Queue an export (one at a time per company)."""
    from apps.core import audit

    from .tasks import build_export

    with transaction.atomic():
        busy = (
            DataExport.objects.select_for_update()
            .filter(company=company, status__in=(DataExport.Status.QUEUED, DataExport.Status.RUNNING))
            .exists()
        )
        if busy:
            raise ExportBusy
        export = DataExport.objects.create(
            company=company, requested_by=by, by_root=by_root, include_files=include_files
        )
        audit.log(
            "company.export_requested",
            actor=by,
            obj=company,
            company=company.pk,
            changes={"files": include_files, "by_root": by_root},
        )
        transaction.on_commit(lambda: build_export.delay(export.pk))
        transaction.on_commit(lambda: _push(export))
    return export


def purge_expired(now=None) -> int:
    """Daily: exports older than KEEP_DAYS lose their file."""
    now = now or timezone.now()
    removed = 0
    for export in DataExport.objects.filter(status=DataExport.Status.READY, expires_at__lte=now):
        export.file.delete(save=False)
        export.status = DataExport.Status.EXPIRED
        export.save(update_fields=["file", "status", "updated_at"])
        removed += 1
    stuck = DataExport.objects.filter(
        status__in=(DataExport.Status.QUEUED, DataExport.Status.RUNNING),
        created_at__lte=now - timedelta(hours=12),
    ).update(status=DataExport.Status.FAILED, error="Did not finish in 12 hours.")
    return removed + stuck
