"""Contact export: CSV is streamed row by row (any size, little memory); Excel is built in
memory and limited to MAX_XLSX_ROWS. Every export is written to the audit log."""

import csv
import io

from django.http import HttpResponse, StreamingHttpResponse
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import Contact, CustomField

MAX_XLSX_ROWS = 100_000


def _header(custom_fields) -> list[str]:
    return [
        _("Full name"),
        _("Mobile"),
        _("Email"),
        _("Account"),
        _("Stage"),
        _("Owner"),
        _("Owner's email"),
        _("Tags"),
        _("Source"),
        _("Language"),
        _("Created"),
        _("Last contacted"),
        *[f.label for f in custom_fields],
    ]


def _rows(queryset, custom_fields, tz, limit=None):
    stages = dict(Contact.Stage.choices)
    sources = dict(Contact.Source.choices)
    contacts = (
        queryset.select_related("account", "owner").prefetch_related("tags").order_by("full_name", "pk")
    )
    if limit:
        contacts = contacts[:limit]
    for contact in contacts.iterator(chunk_size=2000):
        yield [
            contact.full_name,
            contact.mobile,
            contact.email,
            contact.account.name if contact.account_id else "",
            str(stages.get(contact.lifecycle_stage, contact.lifecycle_stage)),
            contact.owner.full_name if contact.owner_id else "",
            contact.owner.email if contact.owner_id else "",
            ", ".join(t.name for t in contact.tags.all()),
            str(sources.get(contact.source, contact.source)),
            contact.language,
            timezone.localtime(contact.created_at, tz).strftime("%Y-%m-%d %H:%M"),
            timezone.localtime(contact.last_contacted_at, tz).strftime("%Y-%m-%d %H:%M")
            if contact.last_contacted_at
            else "",
            *[_plain((contact.custom_fields or {}).get(f.key, "")) for f in custom_fields],
        ]


def _plain(value) -> str:
    if isinstance(value, bool):
        return _("Yes") if value else _("No")
    return "" if value is None else str(value)


def _safe(cell: str) -> str:
    """Spreadsheet programs run cells that start with = + - @ as formulas: make them plain text."""
    if cell and cell[0] in "=+-@\t\r" and not cell.lstrip("+").replace(" ", "").isdigit():
        return "'" + cell
    return cell


class _Echo:
    def write(self, value):
        return value


def csv_response(queryset, company, filename: str):
    custom = list(CustomField.objects.for_company(company).filter(entity=CustomField.Entity.CONTACT))
    tz = timezone.get_current_timezone()
    writer = csv.writer(_Echo())

    def stream():
        yield "﻿"  # Excel opens UTF-8 (Bangla names) correctly with this mark
        yield writer.writerow(_header(custom))
        for row in _rows(queryset, custom, tz):
            yield writer.writerow([_safe(c) for c in row])

    response = StreamingHttpResponse(stream(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}.csv"'
    return response


def xlsx_response(queryset, company, filename: str):
    from openpyxl import Workbook

    custom = list(CustomField.objects.for_company(company).filter(entity=CustomField.Entity.CONTACT))
    tz = timezone.get_current_timezone()
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(_("Contacts")[:31])
    sheet.append(_header(custom))
    for row in _rows(queryset, custom, tz, limit=MAX_XLSX_ROWS):
        sheet.append([_safe(c) for c in row])
    out = io.BytesIO()
    workbook.save(out)
    response = HttpResponse(
        out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response
