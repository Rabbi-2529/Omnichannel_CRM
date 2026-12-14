"""Contact import from CSV or Excel (.xlsx).

1. upload: the file is stored (private storage), its header row and first rows are read.
2. mapping: the user picks, for each column, which contact detail it holds, and what to do with
   duplicates (same mobile number or email as a contact that exists, or an earlier row).
3. run (Celery, queue "imports"): rows are read in batches of BATCH_SIZE and written with bulk
   inserts, so 50,000 rows take seconds, not minutes, and no web request waits for them. Progress
   is pushed to the user's open pages after each batch. Rows that cannot be used go to an error
   file (the row plus the reason) the user can download.
"""

import csv
import io
import time
from collections.abc import Iterator
from pathlib import PurePath

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.accounts.models import User
from apps.companies.models import Company
from apps.core import audit
from apps.core.realtime import push_to_company, push_to_user

from . import services
from .models import Account, Activity, Contact, ContactImport, CustomField

BATCH_SIZE = 1000
MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ROWS = 200_000
PREVIEW_ROWS = 5
ALLOWED_EXTENSIONS = {".csv", ".txt", ".xlsx"}

# Contact details a column can be mapped to (custom fields are added as "cf:<key>").
BASE_FIELDS = [
    ("full_name", gettext_lazy("Full name")),
    ("first_name", gettext_lazy("First name")),
    ("last_name", gettext_lazy("Last name")),
    ("mobile", gettext_lazy("Mobile")),
    ("email", gettext_lazy("Email")),
    ("account", gettext_lazy("Account (organisation)")),
    ("lifecycle_stage", gettext_lazy("Stage")),
    ("tags", gettext_lazy("Tags (comma separated)")),
    ("owner_email", gettext_lazy("Owner's email")),
    ("language", gettext_lazy("Language (en / bn)")),
    ("note", gettext_lazy("Note")),
]

# Header names that are mapped without asking (lower case).
GUESSES = {
    "name": "full_name",
    "full name": "full_name",
    "fullname": "full_name",
    "contact name": "full_name",
    "first name": "first_name",
    "firstname": "first_name",
    "last name": "last_name",
    "lastname": "last_name",
    "surname": "last_name",
    "mobile": "mobile",
    "mobile number": "mobile",
    "phone": "mobile",
    "phone number": "mobile",
    "cell": "mobile",
    "whatsapp": "mobile",
    "email": "email",
    "e-mail": "email",
    "email address": "email",
    "company": "account",
    "organisation": "account",
    "organization": "account",
    "account": "account",
    "stage": "lifecycle_stage",
    "status": "lifecycle_stage",
    "tags": "tags",
    "tag": "tags",
    "labels": "tags",
    "owner": "owner_email",
    "owner email": "owner_email",
    "language": "language",
    "note": "note",
    "notes": "note",
    "comment": "note",
}


def field_choices(company: Company) -> list[tuple[str, str]]:
    custom = CustomField.objects.for_company(company).filter(entity=CustomField.Entity.CONTACT)
    return (
        [("", _("Do not import"))]
        + [(k, str(v)) for k, v in BASE_FIELDS]
        + [(f"cf:{f.key}", f.label) for f in custom]
    )


def guess_mapping(headers: list[str], company: Company) -> dict:
    custom = {
        f.label.strip().lower(): f"cf:{f.key}"
        for f in CustomField.objects.for_company(company).filter(entity=CustomField.Entity.CONTACT)
    }
    mapping, used = {}, set()
    for index, header in enumerate(headers):
        key = " ".join(str(header or "").replace("_", " ").split()).lower()
        target = GUESSES.get(key) or custom.get(key)
        if target and target not in used:
            mapping[str(index)] = target
            used.add(target)
    return mapping


# --- Reading files --------------------------------------------------------------------------------
def _extension(name: str) -> str:
    return PurePath(name).suffix.lower()


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel stores phone numbers as numbers: 8801712345678.0
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value).strip()


def iter_rows(file_obj, name: str) -> Iterator[list[str]]:
    """Every row of the file (header included) as a list of strings."""
    if _extension(name) == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(file_obj, read_only=True, data_only=True)
        try:
            sheet = workbook.worksheets[0]
            for row in sheet.iter_rows(values_only=True):
                cells = [_cell(v) for v in row]
                if any(cells):
                    yield cells
        finally:
            workbook.close()
        return
    text = _decode(file_obj.read())
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    for row in csv.reader(io.StringIO(text), dialect):
        cells = [c.strip() for c in row]
        if any(cells):
            yield cells


def start_import(company: Company, upload, *, by: User) -> ContactImport:
    """Store an uploaded file and read its header and first rows (step 1)."""
    name = PurePath(upload.name).name
    if _extension(name) not in ALLOWED_EXTENSIONS:
        raise ValidationError(_("Upload a CSV or Excel (.xlsx) file."))
    if upload.size > MAX_FILE_BYTES:
        raise ValidationError(_("The file must be smaller than 20 MB."))
    upload.seek(0)
    try:
        rows = iter_rows(upload, name)
        headers = next(rows, None)
        preview = [row for _i, row in zip(range(PREVIEW_ROWS), rows, strict=False)]
    except Exception as exc:  # broken Excel or binary file
        raise ValidationError(
            _("This file cannot be read. Save it as CSV (UTF-8) or .xlsx and try again.")
        ) from exc
    if not headers:
        raise ValidationError(_("The file is empty."))
    upload.seek(0)
    record = ContactImport(company=company, original_name=name[:255], created_by=by)
    record.headers = headers[:100]
    record.preview = [row[:100] for row in preview]
    record.mapping = guess_mapping(record.headers, company)
    record.file.save(name, upload, save=False)
    record.save()
    return record


# --- Running --------------------------------------------------------------------------------------
class _RowError(Exception):
    pass


class ImportRun:
    """One run of an import. Keeps maps of existing contacts (mobile/email -> id) in memory so
    duplicate checks need no query per row."""

    def __init__(self, record: ContactImport):
        self.record = record
        self.company = record.company
        self.region = services.company_region(self.company)
        self.mapping = {int(k): v for k, v in (record.mapping or {}).items() if v}
        self.rule = record.duplicate_rule
        options = record.options or {}
        self.default_tags = list(self.company.crm_tag_set.filter(pk__in=options.get("tag_ids") or []))
        self.default_owner_id = options.get("owner_id")
        self.default_stage = options.get("stage") or Contact.Stage.LEAD
        alive = Contact.objects.for_company(self.company).alive()
        self.by_mobile = dict(alive.exclude(mobile="").values_list("mobile", "pk"))
        self.by_email = dict(alive.exclude(email="").values_list("email", "pk"))
        self.room = services.contact_room(self.company)
        self.accounts = {
            a.name.lower(): a.pk for a in Account.objects.for_company(self.company).only("pk", "name")
        }
        self.users = {
            u.email.lower(): u.pk
            for u in User.objects.filter(company=self.company)
            .exclude(status=User.Status.INACTIVE)
            .only("pk", "email")
        }
        self.custom = {
            f.key: f
            for f in CustomField.objects.for_company(self.company).filter(entity=CustomField.Entity.CONTACT)
        }
        self.tag_cache = {t.name.lower(): t.pk for t in self.company.crm_tag_set.all()}
        self.errors: list[list[str]] = []
        self.width = len(record.headers)

    # -- one row -----------------------------------------------------------------------------------
    def parse(self, row: list[str]) -> dict:
        values = {}
        for index, target in self.mapping.items():
            if index < len(row) and row[index] != "":
                values[target] = row[index]
        first, last = values.pop("first_name", ""), values.pop("last_name", "")
        full_name = " ".join((values.get("full_name") or f"{first} {last}").split())[:150]
        try:
            mobile = services.normalize_phone(values.get("mobile", ""), self.region)
        except ValueError as exc:
            raise _RowError(_("The mobile number is not valid.")) from exc
        try:
            email = services.normalize_email(values.get("email", ""))
        except ValueError as exc:
            raise _RowError(_("The email is not valid.")) from exc
        if not (full_name or mobile or email):
            raise _RowError(_("No name, mobile number or email."))
        stage = (values.get("lifecycle_stage") or "").strip().lower()
        stages = {v: v for v in Contact.Stage.values} | {
            str(label).lower(): v for v, label in Contact.Stage.choices
        }
        language = (values.get("language") or "").strip().lower()[:2]
        owner_id = self.users.get((values.get("owner_email") or "").strip().lower(), self.default_owner_id)
        custom = {}
        for target, raw in values.items():
            if target.startswith("cf:") and target[3:] in self.custom:
                custom[target[3:]] = self.custom_value(self.custom[target[3:]], raw)
        tags = [t for t in (values.get("tags") or "").replace(";", ",").split(",") if t.strip()]
        return {
            "full_name": full_name or mobile or email,
            "mobile": mobile,
            "email": email,
            "account": (values.get("account") or "").strip()[:200],
            "lifecycle_stage": stages.get(stage, "") if stage else "",
            "language": language if language in ("en", "bn") else "",
            "owner_id": owner_id,
            "custom": custom,
            "tags": tags,
            "note": (values.get("note") or "").strip(),
        }

    def custom_value(self, field: CustomField, raw: str):
        kind = field.field_type
        if kind == CustomField.Type.NUMBER:
            try:
                number = float(raw.replace(",", ""))
            except ValueError as exc:
                raise _RowError(_("%(field)s must be a number.") % {"field": field.label}) from exc
            return int(number) if number.is_integer() else number
        if kind == CustomField.Type.CHECKBOX:
            return raw.strip().lower() in ("1", "yes", "true", "y", "x", "হ্যাঁ")
        if kind == CustomField.Type.DATE:
            import datetime as dt

            try:
                return dt.date.fromisoformat(raw[:10]).isoformat()
            except ValueError as exc:
                raise _RowError(
                    _("%(field)s must be a date like 2026-12-31.") % {"field": field.label}
                ) from exc
        if kind == CustomField.Type.CHOICE and field.choices:
            match = {str(c).lower(): c for c in field.choices}.get(raw.strip().lower())
            if match is None:
                raise _RowError(
                    _("%(field)s must be one of: %(choices)s")
                    % {"field": field.label, "choices": ", ".join(field.choices)}
                )
            return match
        return raw[:1000]

    def existing_id(self, data: dict):
        if data["mobile"] and data["mobile"] in self.by_mobile:
            return self.by_mobile[data["mobile"]]
        if data["email"] and data["email"] in self.by_email:
            return self.by_email[data["email"]]
        return None

    def account_id(self, name: str):
        if not name:
            return None
        key = name.lower()
        if key not in self.accounts:
            account = Account.objects.create(
                company=self.company, name=name, created_by=self.record.created_by
            )
            self.accounts[key] = account.pk
        return self.accounts[key]

    def tag_ids(self, names: list[str]) -> list[int]:
        ids = [t.pk for t in self.default_tags]
        missing = [n for n in names if " ".join(n.split()).lower() not in self.tag_cache]
        if missing:
            for tag in services.tags_by_name(self.company, missing):
                self.tag_cache[tag.name.lower()] = tag.pk
        ids += [
            self.tag_cache[" ".join(n.split()).lower()]
            for n in names
            if " ".join(n.split()).lower() in self.tag_cache
        ]
        return list(dict.fromkeys(ids))

    # -- one batch ---------------------------------------------------------------------------------
    def run_batch(self, rows: list[list[str]]) -> None:
        record = self.record
        creates: list[tuple[Contact, dict]] = []
        updates: dict[int, dict] = {}
        pending: dict[str, tuple[Contact, dict]] = {}  # new contacts of this batch by mobile/email
        for row in rows:
            try:
                data = self.parse(row)
            except _RowError as error:
                self.fail(row, str(error))
                continue
            existing = self.existing_id(data)
            batch_twin = None
            if existing is None:
                batch_twin = pending.get(data["mobile"]) or pending.get(data["email"])
            if (existing or batch_twin) and self.rule == ContactImport.Duplicates.SKIP:
                record.skipped_count += 1
                continue
            if existing and self.rule == ContactImport.Duplicates.UPDATE:
                updates.setdefault(existing, {}).update({k: v for k, v in data.items() if v})
                continue
            if batch_twin and self.rule == ContactImport.Duplicates.UPDATE:
                _contact, twin_data = batch_twin
                twin_data.update({k: v for k, v in data.items() if v})
                record.updated_count += 1
                continue
            if self.room <= 0:
                self.fail(row, _("The contact limit of your plan is reached."))
                continue
            self.room -= 1
            contact = Contact(
                company=self.company,
                full_name=data["full_name"],
                mobile=data["mobile"],
                email=data["email"],
                source=Contact.Source.IMPORT,
                created_by=record.created_by,
            )
            creates.append((contact, data))
            for key in (data["mobile"], data["email"]):
                if key:
                    pending.setdefault(key, (contact, data))

        with transaction.atomic():
            for contact, data in creates:
                contact.full_name = data["full_name"] or contact.full_name
                contact.mobile = contact.mobile or data["mobile"]
                contact.email = contact.email or data["email"]
                contact.lifecycle_stage = data["lifecycle_stage"] or self.default_stage
                contact.language = data["language"]
                contact.owner_id = data["owner_id"]
                contact.account_id = self.account_id(data["account"])
                contact.custom_fields = data["custom"]
            Contact.objects.bulk_create([c for c, _d in creates], batch_size=BATCH_SIZE)
            for contact, _data in creates:
                if contact.mobile:
                    self.by_mobile.setdefault(contact.mobile, contact.pk)
                if contact.email:
                    self.by_email.setdefault(contact.email, contact.pk)
            record.created_count += len(creates)
            self.write_updates(updates)
            self.write_tags_and_notes(creates, updates)

    def write_updates(self, updates: dict[int, dict]) -> None:
        if not updates:
            return
        contacts = Contact.objects.in_bulk(list(updates))
        changed = []
        for pk, data in updates.items():
            contact = contacts.get(pk)
            if contact is None:
                continue
            for field in ("full_name", "mobile", "email", "lifecycle_stage", "language"):
                if data.get(field):
                    setattr(contact, field, data[field])
            if data.get("owner_id"):
                contact.owner_id = data["owner_id"]
            if data.get("account"):
                contact.account_id = self.account_id(data["account"])
            if data.get("custom"):
                contact.custom_fields = {**(contact.custom_fields or {}), **data["custom"]}
            contact.updated_at = timezone.now()
            changed.append(contact)
        Contact.objects.bulk_update(
            changed,
            [
                "full_name",
                "mobile",
                "email",
                "lifecycle_stage",
                "language",
                "owner",
                "account",
                "custom_fields",
                "updated_at",
            ],
            batch_size=BATCH_SIZE,
        )
        self.record.updated_count += len(changed)

    def write_tags_and_notes(self, creates, updates) -> None:
        through = Contact.tags.through
        links, notes = [], []
        now = timezone.now()
        items = [(c.pk, d) for c, d in creates] + [(pk, d) for pk, d in updates.items()]
        for pk, data in items:
            for tag_id in self.tag_ids(data.get("tags") or []):
                links.append(through(contact_id=pk, tag_id=tag_id))
            if data.get("note"):
                notes.append(
                    Activity(
                        company=self.company,
                        contact_id=pk,
                        user=self.record.created_by,
                        kind=Activity.Kind.NOTE,
                        body=data["note"][:5000],
                        happened_at=now,
                    )
                )
        if links:
            through.objects.bulk_create(links, ignore_conflicts=True, batch_size=5000)
        if notes:
            Activity.objects.bulk_create(notes, batch_size=BATCH_SIZE)

    def fail(self, row: list[str], reason: str) -> None:
        self.record.failed_count += 1
        if len(self.errors) < 100_000:
            self.errors.append([*row[: self.width], *[""] * (self.width - len(row)), reason])

    # -- the whole file ----------------------------------------------------------------------------
    def run(self) -> None:
        record = self.record
        record.file.open("rb")
        try:
            rows = iter_rows(record.file, record.original_name)
            next(rows, None)  # header
            batch, last_push = [], 0.0
            for row in rows:
                if record.processed_rows + len(batch) >= MAX_ROWS:
                    record.error_message = _("Only the first %(n)s rows were imported.") % {"n": MAX_ROWS}
                    break
                batch.append(row)
                if len(batch) >= BATCH_SIZE:
                    self.run_batch(batch)
                    record.processed_rows += len(batch)
                    batch = []
                    if time.monotonic() - last_push > 0.5:
                        save_progress(record)
                        last_push = time.monotonic()
            if batch:
                self.run_batch(batch)
                record.processed_rows += len(batch)
        finally:
            record.file.close()
        record.total_rows = record.processed_rows
        if self.errors:
            out = io.StringIO()
            writer = csv.writer(out)
            writer.writerow([*record.headers, _("Why it was not imported")])
            writer.writerows(self.errors)
            name = f"{PurePath(record.original_name).stem}-errors.csv"
            record.error_file.save(name, ContentFile(("﻿" + out.getvalue()).encode("utf-8")), save=False)


def count_rows(record: ContactImport) -> int:
    record.file.open("rb")
    try:
        return max(0, sum(1 for _row in iter_rows(record.file, record.original_name)) - 1)
    finally:
        record.file.close()


def save_progress(record: ContactImport) -> None:
    record.save(
        update_fields=[
            "status",
            "total_rows",
            "processed_rows",
            "created_count",
            "updated_count",
            "skipped_count",
            "failed_count",
            "error_message",
            "error_file",
            "started_at",
            "finished_at",
            "updated_at",
        ]
    )
    if record.created_by_id:
        push_to_user(record.created_by_id, "crm.import.progress", record.progress(), on_commit=False)
        if record.is_finished:  # the progress page reloads its card (error file link, buttons)
            push_to_user(
                record.created_by_id, "crm.import.finished", {"id": str(record.public_id)}, on_commit=False
            )


def run_import(import_id: int) -> ContactImport:
    """Celery task body (apps.crm.tasks.run_contact_import)."""
    record = ContactImport.objects.select_related("company", "company__settings").get(pk=import_id)
    if record.status not in (ContactImport.Status.QUEUED, ContactImport.Status.RUNNING):
        return record
    record.status = ContactImport.Status.RUNNING
    record.started_at = timezone.now()
    try:
        record.total_rows = min(count_rows(record), MAX_ROWS)
        save_progress(record)
        ImportRun(record).run()
    except Exception as exc:  # the file broke half way: keep what was imported, tell the user
        record.status = ContactImport.Status.FAILED
        record.error_message = _("The import stopped: %(error)s") % {"error": str(exc)[:200]}
        record.finished_at = timezone.now()
        save_progress(record)
        raise
    record.status = ContactImport.Status.DONE
    record.finished_at = timezone.now()
    save_progress(record)
    audit.log(
        "contacts.imported",
        actor=record.created_by,
        obj=record,
        company=record.company,
        changes={
            "file": record.original_name,
            "created": record.created_count,
            "updated": record.updated_count,
            "skipped": record.skipped_count,
            "failed": record.failed_count,
        },
    )
    push_to_company(record.company_id, "crm.contacts.changed", {"what": "import"}, on_commit=False)
    return record
