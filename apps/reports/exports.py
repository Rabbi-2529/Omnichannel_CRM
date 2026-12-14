"""Excel and PDF files of a report: the same tiles and tables the page shows.

PDF: made by WeasyPrint when it is installed (Linux servers: pip install weasyprint, with Pango);
without it the same page opens ready to print, and the browser's "Save as PDF" makes the file.
"""

from __future__ import annotations

import datetime as dt
import io
import re
from decimal import Decimal

from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils.translation import gettext as _

from .builders import Report

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
NUMBER_FORMATS = {
    "int": "#,##0",
    "pct": "0.0",
    "duration": "#,##0.0",
    "money": "#,##0.00",
    "rating": "0.00",
    "date": "yyyy-mm-dd",
}


def safe(value):
    """Text that Excel would run as a formula (=, +, -, @) is kept as text."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def cell_value(value, kind: str):
    if value is None:
        return None
    if kind == "duration":
        return round(float(value) / 60, 1)  # minutes
    if kind == "pct" or kind == "rating":
        return round(float(value), 2)
    if kind == "money":
        return float(Decimal(str(value)))
    if kind == "date" or isinstance(value, dt.date):
        return value
    if kind == "text":
        return safe(str(value))
    return value


def column_title(column) -> str:
    if column.kind == "duration":
        return _("%(name)s (minutes)") % {"name": column.label}
    if column.kind == "pct":
        return f"{column.label} (%)"
    return str(column.label)


def sheet_title(title: str, used: set) -> str:
    name = re.sub(r"[\[\]:*?/\\]", " ", str(title)).strip()[:31] or "Sheet"
    base, n = name, 2
    while name.lower() in used:
        suffix = f" {n}"
        name = base[: 31 - len(suffix)] + suffix
        n += 1
    used.add(name.lower())
    return name


def xlsx_response(report: Report, *, title: str, filters: list, filename: str, brand: str) -> HttpResponse:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    used: set = set()
    summary = workbook.active
    summary.title = sheet_title(_("Summary"), used)
    summary.append([safe(f"{brand} · {title}")])
    summary["A1"].font = Font(bold=True, size=14)
    for label, value in filters:
        summary.append([str(label), safe(str(value))])
    summary.append([])
    summary.append([_("Number"), _("Value"), _("Change")])
    for cell in summary[summary.max_row]:
        cell.font = Font(bold=True)
    for item in report.tiles:
        label = str(item.label) + (" (" + _("now") + ")" if item.live else "")
        if item.kind == "duration":
            label = _("%(name)s (minutes)") % {"name": label}
        elif item.kind == "pct":
            label += " (%)"
        delta = None if item.delta is None else round(item.delta, 1)
        summary.append([label, cell_value(item.value, item.kind), delta])
        summary.cell(summary.max_row, 2).number_format = NUMBER_FORMATS.get(item.kind, "General")
    for note in report.notes:
        summary.append([])
        summary.append([safe(str(note))])
    summary.column_dimensions["A"].width = 42
    summary.column_dimensions["B"].width = 18

    for table in report.all_tables():
        sheet = workbook.create_sheet(sheet_title(table.title, used))
        sheet.append([column_title(c) for c in table.columns])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in table.rows:
            sheet.append([cell_value(v, c.kind) for v, c in zip(row, table.columns, strict=False)])
            for i, column in enumerate(table.columns, start=1):
                sheet.cell(sheet.max_row, i).number_format = NUMBER_FORMATS.get(column.kind, "General")
        if table.note:
            sheet.append([])
            sheet.append([safe(str(table.note))])
        for i, column in enumerate(table.columns, start=1):
            sheet.column_dimensions[get_column_letter(i)].width = 28 if column.kind == "text" else 16
        sheet.freeze_panes = "A2"

    out = io.BytesIO()
    workbook.save(out)
    response = HttpResponse(out.getvalue(), content_type=XLSX)
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


def pdf_response(request, context: dict, *, filename: str) -> HttpResponse:
    html = render_to_string("reports/print.html", {**context, "auto_print": False}, request=request)
    try:
        from weasyprint import HTML
    except (ImportError, OSError):  # not installed, or its Pango libraries are missing
        html = render_to_string("reports/print.html", {**context, "auto_print": True}, request=request)
        return HttpResponse(html)
    pdf = HTML(string=html, base_url=request.build_absolute_uri("/")).write_pdf()
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    return response
