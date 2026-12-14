from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_GET

from apps.core import audit
from apps.core.access import company_required, feature_required
from apps.rbac.decorators import require_perm

from . import builders, exports, services
from .forms import PERIODS, ReportFilterForm


@dataclass(frozen=True)
class ReportPage:
    key: str
    label: str
    icon: str
    build: Callable
    url_name: str
    feature: str | None = None
    all_only: bool = False  # needs reports.view_all (numbers that belong to no agent)

    def allowed(self, request) -> bool:
        if self.feature and not request.company.has_feature(self.feature):
            return False
        return not self.all_only or request.user.can("reports.view_all")


PAGES = [
    ReportPage("overview", _("Overview"), "ti-chart-bar", builders.overview, "app:reports"),
    ReportPage(
        "conversations",
        _("Conversations"),
        "ti-messages",
        builders.conversations,
        "app:reports_conversations",
    ),
    ReportPage("agents", _("Agents"), "ti-users", builders.agents, "app:reports_agents"),
    ReportPage(
        "helpdesk", _("Tickets and SLA"), "ti-ticket", builders.helpdesk, "app:reports_helpdesk", "helpdesk"
    ),
    ReportPage("csat", _("Satisfaction"), "ti-mood-smile", builders.csat, "app:reports_csat", "helpdesk"),
    ReportPage("sales", _("Sales"), "ti-briefcase", builders.sales, "app:reports_sales", "sales"),
    ReportPage(
        "campaigns",
        _("Campaigns"),
        "ti-speakerphone",
        builders.campaigns,
        "app:reports_campaigns",
        "campaigns",
        True,
    ),
]
PAGE = {page.key: page for page in PAGES}


def VIZ_TEXT() -> dict:  # noqa: N802
    """Words static/js/charts.js needs (units of durations, the currency sign)."""
    return {
        "s": str(_("sec")),
        "min": str(_("min")),
        "h": str(_("h")),
        "d": str(_("days")),
        "currency": "৳",
        "language": translation.get_language() or "en",
    }


def _report(request, key: str):
    page = PAGE[key]
    if page.all_only and not request.user.can("reports.view_all"):
        raise PermissionDenied
    own_only = not request.user.can("reports.view_all")
    form = ReportFilterForm(request.GET, company=request.company, user=request.user, own_only=own_only)
    ask = builders.Ask(request.company, request.user, form)
    report = page.build(ask)
    context = {
        "page": page,
        "pages": [p for p in PAGES if p.allowed(request)],
        "form": form,
        "ask": ask,
        "report": report,
        "period_label": PERIODS.get(form.chosen_period, ""),
        "filters": form.describe(),
        "own_only": own_only,
        "can_export": request.user.can("reports.export"),
        "query": _query_without_export(request),
        "today": services.local_today(request.company),
        "made_at": timezone.now(),
        "viz_i18n": VIZ_TEXT(),
    }
    file_format = request.GET.get("export")
    if file_format in ("xlsx", "pdf"):
        if not context["can_export"]:
            raise PermissionDenied
        audit.log(
            "reports.exported",
            request=request,
            company=request.company,
            changes={"report": key, "format": file_format, "from": str(ask.start), "to": str(ask.end)},
        )
        filename = f"report-{key}-{ask.start:%Y-%m-%d}-{ask.end:%Y-%m-%d}"
        if file_format == "xlsx":
            return exports.xlsx_response(
                report,
                title=str(page.label),
                filters=form.describe(),
                filename=filename,
                brand=request.company.name,
            )
        return exports.pdf_response(request, context, filename=filename)
    return render(request, "reports/report.html", context)


def _query_without_export(request) -> str:
    query = request.GET.copy()
    query.pop("export", None)
    return query.urlencode()


def _page_view(key: str, feature: str | None):
    def view(request):
        return _report(request, key)

    view.__name__ = f"report_{key}"
    view = require_GET(view)
    view = require_perm("reports.view_own")(view)
    if feature:
        view = feature_required(feature)(view)
    return company_required(view)


overview = _page_view("overview", None)
conversations = _page_view("conversations", None)
agents = _page_view("agents", None)
helpdesk = _page_view("helpdesk", "helpdesk")
csat = _page_view("csat", "helpdesk")
sales = _page_view("sales", "sales")
campaigns = _page_view("campaigns", "campaigns")


@company_required
@require_perm("reports.view_own")
@require_GET
def dashboard_card(request):
    """The "last 7 days" card of the dashboard (loaded after the page, then live)."""
    company = request.company
    today = services.local_today(company)
    start = today - dt.timedelta(days=6)
    own = not request.user.can("reports.view_all")
    where = services.Slice(agent_id=request.user.pk if own else None)
    current = services.total(services.load(company, start, today, where))
    previous = services.total(
        services.load(company, start - dt.timedelta(days=7), start - dt.timedelta(days=1), where)
    )
    tiles = [
        builders.tile(_("New conversations"), current.conversations_new, previous.conversations_new, good=""),
        builders.tile(_("Resolved"), current.conversations_resolved, previous.conversations_resolved),
        builders.tile(
            _("Average first reply"),
            current.avg_first_response,
            previous.avg_first_response,
            "duration",
            good="down",
        ),
    ]
    if company.has_feature("helpdesk"):
        tiles.append(
            builders.tile(
                _("Satisfaction"),
                current.csat_score,
                previous.csat_score,
                "pct",
                hint=builders.ratings_hint(current.csat_answers),
                pct=True,
            )
        )
    return render(request, "reports/partials/dashboard_card.html", {"tiles": tiles, "own_only": own})
