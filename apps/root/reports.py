"""Root platform reports: companies, usage and revenue (apps/reports/platform.py counts them)."""

from django.db.models import Count, Q
from django.shortcuts import render
from django.utils import formats, timezone
from django.utils.translation import gettext as _

from apps.companies.models import Company
from apps.core import audit
from apps.core.access import root_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.rbac.decorators import require_perm
from apps.reports import exports
from apps.reports import platform as numbers
from apps.reports.builders import Column, Report, Table, Tile, bar_chart, line_chart
from apps.reports.services import Totals
from apps.reports.views import VIZ_TEXT as viz_text

USAGE_COLUMNS = ["name", "status", "users_n", "channels_n", "contacts_n", "messages_n", "last_message_at"]


def _search(queryset, term):
    return queryset.filter(Q(name__icontains=term) | Q(email__icontains=term) | Q(plan__name__icontains=term))


def build_report() -> Report:
    months = numbers.last_months(12)
    this_month = numbers.month_start()
    by_status = dict(Company.objects.values_list("status").annotate(n=Count("pk")))
    mrr, mrr_by_plan = numbers.monthly_revenue()
    paying = numbers.running_paid_subscriptions().values("company").distinct().count()
    report = Report()
    report.tiles = [
        Tile(
            _("Companies"),
            sum(n for s, n in by_status.items() if s != Company.Status.CLOSED),
            good="",
            hint=_("Not closed"),
        ),
        Tile(_("Paying companies"), paying, good="", live=True),
        Tile(_("On trial"), by_status.get(Company.Status.TRIAL, 0), good="", live=True),
        Tile(
            _("Monthly revenue"), mrr, "money", good="", live=True, hint=_("Paid subscriptions running today")
        ),
        Tile(
            _("New companies this month"), Company.objects.filter(created_at__gte=this_month).count(), good=""
        ),
        Tile(_("Messages this month"), numbers.messages_this_month(), good="", hint=_("Every company")),
    ]

    def per_month(values):
        return [(month, Totals({"value": value})) for month, value in zip(months, values, strict=True)]

    new = line_chart(
        "new-companies",
        _("New companies per month"),
        per_month(numbers.companies_per_month(months)),
        [(_("New companies"), "value")],
    )
    booked = line_chart(
        "booked",
        _("Revenue booked per month"),
        per_month(numbers.booked_per_month(months)),
        [(_("Booked"), "value")],
        kind="money",
    )
    for chart in (new, booked):
        chart.wide = False
        chart.unit = "month"
        chart.table.columns[0] = Column(_("Month"), "text")
        chart.table.rows = [[formats.date_format(row[0], "M Y")] + row[1:] for row in chart.table.rows]
    report.charts += [new, booked]
    report.charts.append(
        bar_chart(
            "revenue-by-plan",
            _("Monthly revenue by plan"),
            list(mrr_by_plan.items()),
            _("Plan"),
            _("Monthly revenue"),
            kind="money",
        )
    )
    report.charts.append(
        bar_chart(
            "by-status",
            _("Companies by status"),
            [(str(label), by_status.get(value, 0)) for value, label in Company.Status.choices],
            _("Status"),
            _("Companies"),
            ordered=True,
        )
    )
    return report


def usage_table(limit: int = 5000) -> Table:
    rows = []
    for company in numbers.usage_queryset().order_by("-messages_n", "name")[:limit]:
        rows.append(
            [
                company.name,
                company.plan.name if company.plan_id else "–",
                company.get_status_display(),
                company.users_n,
                company.limit("max_users"),
                company.channels_n,
                company.contacts_n,
                company.messages_n,
                company.limit("monthly_messages"),
            ]
        )
    return Table(
        "usage",
        _("Usage this month"),
        [
            Column(_("Company"), "text"),
            Column(_("Plan"), "text"),
            Column(_("Status"), "text"),
            Column(_("Users"), "int"),
            Column(_("Users allowed"), "int"),
            Column(_("Channels"), "int"),
            Column(_("Contacts"), "int"),
            Column(_("Messages"), "int"),
            Column(_("Messages allowed"), "int"),
        ],
        rows,
    )


@root_required
@require_perm("root.reports.view")
def reports(request):
    if is_datatable_request(request):
        return datatable_response(
            request,
            numbers.usage_queryset(),
            columns=USAGE_COLUMNS,
            search=_search,
            row_template="root/reports/_usage_row.html",
            default_order=["-messages_n", "name"],
        )
    report = build_report()
    if request.GET.get("export") == "xlsx":
        audit.log("reports.exported", request=request, changes={"report": "platform", "format": "xlsx"})
        report.tables.append(usage_table())
        stamp = timezone.localdate()
        return exports.xlsx_response(
            report,
            title=_("Platform reports"),
            filters=[(_("Made"), f"{timezone.localtime():%d %b %Y %H:%M}")],
            filename=f"platform-report-{stamp:%Y-%m-%d}",
            brand=str(_("Root panel")),
        )
    return render(
        request,
        "root/reports/reports.html",
        {"report": report, "viz_i18n": viz_text()},
    )
