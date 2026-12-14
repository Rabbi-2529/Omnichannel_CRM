"""Server side of DataTables (static/js/ui.js turns <table data-datatable> into one).

A list view serves its page as usual and, when DataTables asks for rows (the request carries
"draw"), answers with JSON instead:

    if is_datatable_request(request):
        return datatable_response(
            request,
            queryset,                       # already limited to what this user may see
            columns=["name", "plan__name", None, ...],   # sort field per column; None = not sortable
            search=lambda qs, term: qs.filter(name__icontains=term),
            row_template="root/companies/_row.html",
        )

The row template gets the row as `obj` and renders its cells separated by CELL_SEPARATOR, so every
cell is HTML from a Django template (translated, escaped). row_attrs(obj) -> dict gives the <tr>
attributes, e.g. {"data-href": url} to open the row on click.

Real time: <table data-rt-reload="event.type"> reloads its current page when that event arrives.
"""

from collections.abc import Callable, Sequence

from django.db.models import QuerySet
from django.http import JsonResponse
from django.template.loader import render_to_string

CELL_SEPARATOR = "<!--cell-->"
MAX_PAGE = 100


def is_datatable_request(request) -> bool:
    return request.method == "GET" and "draw" in request.GET


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def datatable_response(
    request,
    queryset: QuerySet,
    *,
    columns: Sequence[str | None],
    row_template: str,
    search: Callable[[QuerySet, str], QuerySet] | None = None,
    filters: Callable[[QuerySet, dict], QuerySet] | None = None,
    row_attrs: Callable[[object], dict] | None = None,
    context: dict | None = None,
    default_order: Sequence[str] = ("-pk",),
) -> JsonResponse:
    params = request.GET
    draw = _int(params.get("draw"), 0)
    start = max(0, _int(params.get("start"), 0))
    length = _int(params.get("length"), 25)
    length = 25 if length <= 0 else min(length, MAX_PAGE)

    total = queryset.count()
    if filters is not None:
        queryset = filters(queryset, params)
    term = (params.get("search[value]") or "").strip()
    if term and search is not None:
        queryset = search(queryset, term)
    filtered = queryset.count() if (term or filters is not None) else total

    order = []
    for i in range(len(columns)):
        index = params.get(f"order[{i}][column]")
        if index is None:
            break
        index = _int(index, -1)
        if 0 <= index < len(columns) and columns[index]:
            field = columns[index]
            descending = params.get(f"order[{i}][dir]") == "desc"
            order.append(f"-{field}" if descending else field)
    queryset = queryset.order_by(*(order or default_order), "-pk")

    rows = []
    base = dict(context or {})
    for obj in queryset[start : start + length]:
        html = render_to_string(row_template, {**base, "obj": obj}, request=request)
        cells = [cell.strip() for cell in html.split(CELL_SEPARATOR)][: len(columns)]
        cells += [""] * (len(columns) - len(cells))
        row = {str(i): cell for i, cell in enumerate(cells)}
        if row_attrs is not None:
            row["DT_RowAttr"] = row_attrs(obj)
        rows.append(row)

    return JsonResponse({"draw": draw, "recordsTotal": total, "recordsFiltered": filtered, "data": rows})
