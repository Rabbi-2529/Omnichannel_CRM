"""What each report shows: tiles (headline numbers), charts and tables.

Every chart has a table with the same numbers (its "Show as table" view), and the Excel export is
made of these tables, so the page, the table view and the file always agree.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cached_property

from django.db.models import Count, Q, Sum
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from . import services
from .services import Slice, Totals, change


# --- Pieces ----------------------------------------------------------------------------------------
@dataclass
class Column:
    label: str
    kind: str = "int"  # text, int, pct, duration, money, rating, date


@dataclass
class Table:
    key: str
    title: str
    columns: list[Column]
    rows: list[list]
    note: str = ""

    def cells(self) -> list[list[tuple]]:
        """Rows of (value, kind) for the templates."""
        return [
            [(value, column.kind) for value, column in zip(row, self.columns, strict=False)]
            for row in self.rows
        ]


@dataclass
class Tile:
    label: str
    value: object
    kind: str = "int"
    delta: float | None = None
    delta_unit: str = "%"  # "%" = change in %, "pts" = difference in percentage points
    good: str = "up"  # which way is good: "up", "down" or "" (neither)
    hint: str = ""
    live: bool = False  # a number of right now, not of the period


@dataclass
class Chart:
    key: str
    title: str
    kind: str  # "line" or "bars"
    table: Table
    value_kind: str = "int"
    labels: list = field(default_factory=list)  # line: the days
    series: list = field(default_factory=list)  # line: [(name, [values])]
    items: list = field(default_factory=list)  # bars: [(label, value)]
    ordered: bool = False  # bars of an ordered scale (stages, ratings) keep their order
    wide: bool = False
    empty: bool = False
    unit: str = "day"  # line: one point a "day" or a "month"

    def payload(self) -> dict:
        """Data for static/js/charts.js."""
        if self.kind == "line":
            return {
                "kind": "line",
                "value_kind": self.value_kind,
                "unit": self.unit,
                "labels": [d.isoformat() for d in self.labels],
                "series": [
                    {"name": str(name), "values": [_plain(v) for v in values]} for name, values in self.series
                ],
            }
        return {"kind": "bars", "value_kind": self.value_kind}


@dataclass
class Report:
    tiles: list[Tile] = field(default_factory=list)
    charts: list[Chart] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def all_tables(self) -> list[Table]:
        return [chart.table for chart in self.charts] + self.tables


def _plain(value):
    if isinstance(value, Decimal):
        return float(value)
    return value


def line_chart(key, title, day_totals, series, kind="int", wide=True) -> Chart:
    """series: [(name, metric name or function of Totals)]."""
    labels = [day for day, _t in day_totals]
    values = []
    for name, metric in series:
        get = metric if callable(metric) else (lambda t, m=metric: t[m])
        values.append((name, [get(t) for _d, t in day_totals]))
    columns = [Column(_("Day"), "date")] + [Column(str(name), kind) for name, _m in series]
    rows = [[labels[i]] + [vals[i] for _n, vals in values] for i in range(len(labels))]
    empty = not any(v for _n, vals in values for v in vals)
    return Chart(
        key,
        title,
        "line",
        Table(key, title, columns, rows),
        kind,
        labels=labels,
        series=values,
        wide=wide,
        empty=empty,
    )


def bar_chart(key, title, items, label_column, value_column, kind="int", ordered=False) -> Chart:
    if not ordered:
        items = sorted(items, key=lambda item: item[1] or 0, reverse=True)
    table = Table(
        key, title, [Column(label_column, "text"), Column(value_column, kind)], [list(i) for i in items]
    )
    empty = not any(value for _l, value in items)
    return Chart(key, title, "bars", table, kind, items=items, ordered=ordered, empty=empty)


def tile(label, current, previous, kind="int", good="up", hint="", pct=False) -> Tile:
    if pct:
        delta = None if current is None or previous is None else float(current) - float(previous)
        return Tile(label, current, kind, delta, "pts", good, hint)
    return Tile(label, current, kind, change(current, previous), "%", good, hint)


def ratings_hint(count) -> str:
    return ngettext("%(n)s rating", "%(n)s ratings", count) % {"n": f"{count:,}"}


CONVERSATION_COLUMNS = [
    (lambda: _("New"), "int", lambda t: t.conversations_new),
    (lambda: _("Resolved"), "int", lambda t: t.conversations_resolved),
    (lambda: _("Messages received"), "int", lambda t: t.messages_in),
    (lambda: _("Replies sent"), "int", lambda t: t.messages_out),
    (lambda: _("Average first reply"), "duration", lambda t: t.avg_first_response),
    (lambda: _("Average time to resolve"), "duration", lambda t: t.avg_resolution),
]


# --- What a report is asked for --------------------------------------------------------------------
class Ask:
    """One report request: the company, who asks, the period and the filters."""

    def __init__(self, company, user, form):
        self.company, self.user, self.form = company, user, form
        self.start, self.end = form.dates()
        length = (self.end - self.start).days + 1
        self.prev_end = self.start - dt.timedelta(days=1)
        self.prev_start = self.prev_end - dt.timedelta(days=length - 1)
        self.own = form.own_only
        self._rows: dict = {}

    def has(self, feature: str) -> bool:
        return self.company.has_feature(feature)

    def where(self, *, channel=True, team=True) -> Slice:
        return self.form.where(channel=channel, team=team)

    def rows(self, previous=False, **opts) -> list[dict]:
        key = (previous, tuple(sorted(opts.items())))
        if key not in self._rows:
            start, end = (self.prev_start, self.prev_end) if previous else (self.start, self.end)
            self._rows[key] = services.load(self.company, start, end, self.where(**opts))
        return self._rows[key]

    def totals(self, previous=False, **opts) -> Totals:
        return services.total(self.rows(previous, **opts))

    def per_day(self, **opts) -> list:
        return services.by_day(self.rows(**opts), self.start, self.end)

    @cached_property
    def channel_names(self) -> dict:
        from apps.channels.models import ChannelAccount

        names = dict(ChannelAccount.objects.for_company(self.company).values_list("pk", "name"))
        names[None] = _("No channel")
        return names

    @cached_property
    def team_names(self) -> dict:
        from apps.rbac.models import Team

        names = dict(Team.objects.for_company(self.company).values_list("pk", "name"))
        names[None] = _("No team")
        return names

    @cached_property
    def agent_names(self) -> dict:
        names = {
            pk: name or email
            for pk, name, email in self.company.users.values_list("pk", "full_name", "email")
        }
        names[None] = _("Nobody assigned")
        return names

    def dimension_table(self, key, title, dimension, names, columns, rows=None, keep=None) -> Table:
        groups = services.group(self.rows() if rows is None else rows, dimension)
        for wanted in keep or ():
            groups.setdefault(wanted, Totals())
        ordered = sorted(groups.items(), key=lambda kv: (kv[0] is None, str(names.get(kv[0], "")).lower()))
        head = {"channel_id": _("Channel"), "team_id": _("Team"), "agent_id": _("Agent")}[dimension]
        return Table(
            key,
            title,
            [Column(head, "text")] + [Column(label(), kind) for label, kind, _get in columns],
            [[names.get(k, "–")] + [get(t) for _l, _k, get in columns] for k, t in ordered],
        )

    # Live filters for "right now" numbers read from the real tables
    def live_filter(self, qs, *, channel="channel_account_id", team="team_id", agent="assigned_to_id"):
        where = self.where()
        if where.channel_id is not None and channel:
            qs = qs.filter(**{channel: where.channel_id})
        if where.team_id is not None and team:
            qs = qs.filter(**{team: where.team_id})
        if where.agent_id is not None and agent:
            qs = qs.filter(**{agent: where.agent_id})
        return qs

    def in_period(self, field: str) -> Q:
        low = services.day_start(self.company, self.start)
        high = services.day_start(self.company, self.end + dt.timedelta(days=1))
        return Q(**{f"{field}__gte": low, f"{field}__lt": high})


# --- The reports -----------------------------------------------------------------------------------
def overview(ask: Ask) -> Report:
    t, p = ask.totals(), ask.totals(previous=True)
    report = Report()
    report.tiles = [
        tile(_("New conversations"), t.conversations_new, p.conversations_new, good=""),
        tile(_("Resolved"), t.conversations_resolved, p.conversations_resolved),
        tile(_("Average first reply"), t.avg_first_response, p.avg_first_response, "duration", good="down"),
        tile(_("Average time to resolve"), t.avg_resolution, p.avg_resolution, "duration", good="down"),
    ]
    if ask.has("helpdesk"):
        report.tiles.append(
            tile(
                _("Satisfaction"),
                t.csat_score,
                p.csat_score,
                "pct",
                hint=ratings_hint(t.csat_answers),
                pct=True,
            )
        )
        report.tiles.append(tile(_("SLA met"), t.sla_met_rate, p.sla_met_rate, "pct", pct=True))
    if ask.has("sales"):
        won = ngettext("%(n)s deal", "%(n)s deals", t.deals_won) % {"n": t.deals_won}
        report.tiles.append(tile(_("Won"), t.deals_won_value, p.deals_won_value, "money", hint=won))
    report.charts.append(
        line_chart(
            "per-day",
            _("Conversations per day"),
            ask.per_day(),
            [(_("New"), "conversations_new"), (_("Resolved"), "conversations_resolved")],
        )
    )
    channels = services.group(ask.rows(), "channel_id")
    report.charts.append(
        bar_chart(
            "by-channel",
            _("New conversations by channel"),
            [
                (ask.channel_names.get(k, "–"), v.conversations_new)
                for k, v in channels.items()
                if v.conversations_new
            ],
            _("Channel"),
            _("New conversations"),
        )
    )
    if not ask.own:
        agents = services.group(ask.rows(), "agent_id")
        items = [
            (ask.agent_names.get(k, "–"), v.conversations_resolved)
            for k, v in agents.items()
            if k is not None
        ]
        report.charts.append(
            bar_chart(
                "by-agent",
                _("Resolved by agent"),
                sorted(items, key=lambda i: i[1], reverse=True)[:10],
                _("Agent"),
                _("Resolved"),
            )
        )
    return report


def conversations(ask: Ask) -> Report:
    from apps.inbox.models import Conversation

    t, p = ask.totals(), ask.totals(previous=True)
    report = Report()
    report.tiles = [
        tile(_("New conversations"), t.conversations_new, p.conversations_new, good=""),
        tile(_("Resolved"), t.conversations_resolved, p.conversations_resolved),
        tile(_("Messages received"), t.messages_in, p.messages_in, good=""),
        tile(_("Replies sent"), t.messages_out, p.messages_out),
        tile(_("Average first reply"), t.avg_first_response, p.avg_first_response, "duration", good="down"),
        tile(_("Average time to resolve"), t.avg_resolution, p.avg_resolution, "duration", good="down"),
    ]
    now = ask.live_filter(Conversation.objects.filter(company=ask.company, status=Conversation.Status.OPEN))
    report.tiles += [
        Tile(_("Open conversations"), now.count(), live=True, good=""),
        Tile(
            _("Waiting for a reply"),
            now.filter(waiting_since__isnull=False).count(),
            live=True,
            good="down",
        ),
    ]
    if ask.where().agent_id is None:
        report.tiles.append(
            Tile(_("Nobody assigned"), now.filter(assigned_to__isnull=True).count(), live=True, good="down")
        )
    day_totals = ask.per_day()
    report.charts += [
        line_chart(
            "per-day",
            _("Conversations per day"),
            day_totals,
            [(_("New"), "conversations_new"), (_("Resolved"), "conversations_resolved")],
        ),
        line_chart(
            "messages-per-day",
            _("Messages per day"),
            day_totals,
            [
                (_("Received"), "messages_in"),
                (_("Replies sent"), "messages_out"),
                (_("Automatic"), "messages_auto"),
            ],
        ),
    ]
    channels = services.group(ask.rows(), "channel_id")
    report.charts.append(
        bar_chart(
            "by-channel",
            _("Messages received by channel"),
            [(ask.channel_names.get(k, "–"), v.messages_in) for k, v in channels.items() if v.messages_in],
            _("Channel"),
            _("Messages received"),
        )
    )
    report.tables.append(
        ask.dimension_table(
            "channels", _("By channel"), "channel_id", ask.channel_names, CONVERSATION_COLUMNS
        )
    )
    if ask.where().team_id is None:
        report.tables.append(
            ask.dimension_table("teams", _("By team"), "team_id", ask.team_names, CONVERSATION_COLUMNS)
        )
    return report


def agents(ask: Ask) -> Report:
    columns = list(CONVERSATION_COLUMNS[:2]) + [CONVERSATION_COLUMNS[3]] + list(CONVERSATION_COLUMNS[4:])
    columns[0] = (lambda: _("Conversations"), "int", lambda t: t.conversations_new)
    if ask.has("helpdesk"):
        columns += [
            (lambda: _("Tickets resolved"), "int", lambda t: t.tickets_resolved),
            (lambda: _("Ratings"), "int", lambda t: t.csat_answers),
            (lambda: _("Satisfaction"), "pct", lambda t: t.csat_score),
        ]
    if ask.has("sales"):
        columns += [
            (lambda: _("Deals won"), "int", lambda t: t.deals_won),
            (lambda: _("Won value"), "money", lambda t: t.deals_won_value),
        ]
    report = Report()
    if ask.own:
        keep = [ask.user.pk]
    else:
        keep = list(ask.company.users.filter(status="active").values_list("pk", flat=True))
        if ask.where().agent_id is not None:
            keep = [ask.where().agent_id]
    table = ask.dimension_table("agents", _("Agents"), "agent_id", ask.agent_names, columns, keep=keep)
    table.note = _(
        "Conversations, tickets and ratings count for the agent they are assigned to; replies for the agent "
        "who wrote them; deals for their owner."
    )
    groups = services.group(ask.rows(), "agent_id")
    items = [
        (ask.agent_names.get(k, "–"), v.conversations_resolved) for k, v in groups.items() if k is not None
    ]
    report.charts.append(bar_chart("resolved", _("Resolved by agent"), items, _("Agent"), _("Resolved")))
    report.charts.append(
        bar_chart(
            "replies",
            _("Replies sent by agent"),
            [(ask.agent_names.get(k, "–"), v.messages_out) for k, v in groups.items() if k is not None],
            _("Agent"),
            _("Replies sent"),
        )
    )
    report.tables.append(table)
    return report


def helpdesk(ask: Ask) -> Report:
    from apps.tickets.models import Ticket

    t, p = ask.totals(), ask.totals(previous=True)
    report = Report()
    report.tiles = [
        tile(_("New tickets"), t.tickets_new, p.tickets_new, good=""),
        tile(_("Resolved tickets"), t.tickets_resolved, p.tickets_resolved),
        tile(
            _("Average time to resolve"),
            t.avg_ticket_resolution,
            p.avg_ticket_resolution,
            "duration",
            good="down",
        ),
        tile(_("SLA met"), t.sla_met_rate, p.sla_met_rate, "pct", pct=True),
        tile(_("First reply too late"), t.sla_first_breached, p.sla_first_breached, good="down"),
        tile(_("Resolved too late"), t.sla_resolve_breached, p.sla_resolve_breached, good="down"),
    ]
    tickets = ask.live_filter(
        Ticket.objects.filter(company=ask.company), channel="conversation__channel_account_id"
    )
    open_now = tickets.filter(status__in=(Ticket.Status.OPEN, Ticket.Status.PENDING))
    report.tiles += [
        Tile(_("Open tickets"), open_now.count(), live=True, good=""),
        Tile(
            _("Late tickets"),
            open_now.filter(Q(first_response_breached=True) | Q(resolve_breached=True)).count(),
            live=True,
            good="down",
        ),
    ]
    report.charts.append(
        line_chart(
            "per-day",
            _("Tickets per day"),
            ask.per_day(),
            [(_("New"), "tickets_new"), (_("Resolved"), "tickets_resolved")],
        )
    )
    by_priority = dict(open_now.order_by().values_list("priority").annotate(n=Count("pk")))
    order = [Ticket.Priority.URGENT, Ticket.Priority.HIGH, Ticket.Priority.NORMAL, Ticket.Priority.LOW]
    report.charts.append(
        bar_chart(
            "open-by-priority",
            _("Open tickets by priority (now)"),
            [(str(p_.label), by_priority.get(p_.value, 0)) for p_ in order],
            _("Priority"),
            _("Open tickets"),
            ordered=True,
        )
    )
    new = tickets.filter(ask.in_period("created_at"))
    categories = new.order_by().values_list("category__name").annotate(n=Count("pk"))
    report.charts.append(
        bar_chart(
            "by-category",
            _("New tickets by category"),
            [(name or _("No category"), n) for name, n in categories],
            _("Category"),
            _("New tickets"),
        )
    )
    resolved = tickets.filter(ask.in_period("resolved_at"), sla_policy__isnull=False)
    sla_rows = []
    for priority in order:
        group = resolved.filter(priority=priority).aggregate(
            n=Count("pk"),
            late=Count("pk", filter=Q(first_response_breached=True) | Q(resolve_breached=True)),
            first=Count("pk", filter=Q(first_response_breached=True)),
            resolve=Count("pk", filter=Q(resolve_breached=True)),
        )
        met = None if not group["n"] else (group["n"] - group["late"]) * 100 / group["n"]
        sla_rows.append([str(priority.label), group["n"], met, group["first"], group["resolve"]])
    report.tables.append(
        Table(
            "sla",
            _("SLA by priority (tickets resolved in the period)"),
            [
                Column(_("Priority"), "text"),
                Column(_("Tickets with an SLA"), "int"),
                Column(_("SLA met"), "pct"),
                Column(_("First reply too late"), "int"),
                Column(_("Resolved too late"), "int"),
            ],
            sla_rows,
        )
    )
    return report


def csat(ask: Ask) -> Report:
    from apps.tickets.models import CsatSurvey

    t, p = ask.totals(), ask.totals(previous=True)
    report = Report()
    average = None if t.csat_average is None else round(t.csat_average, 2)
    previous_average = None if p.csat_average is None else round(p.csat_average, 2)
    report.tiles = [
        tile(_("Satisfaction"), t.csat_score, p.csat_score, "pct", hint=_("Rated 4 or 5"), pct=True),
        tile(_("Average rating"), average, previous_average, "rating"),
        tile(_("Ratings"), t.csat_answers, p.csat_answers, good=""),
        tile(
            _("Answered"),
            t.csat_response_rate,
            p.csat_response_rate,
            "pct",
            hint=_("Of the questions sent"),
            pct=True,
        ),
    ]
    surveys = ask.live_filter(
        CsatSurvey.objects.filter(company=ask.company, rating__isnull=False),
        channel="conversation__channel_account_id",
        team="conversation__team_id",
        agent="agent_id",
    ).filter(ask.in_period("answered_at"))
    counts = dict(surveys.order_by().values_list("rating").annotate(n=Count("pk")))
    report.charts.append(
        bar_chart(
            "ratings",
            _("Ratings"),
            [(f"{stars} ★", counts.get(stars, 0)) for stars in (5, 4, 3, 2, 1)],
            _("Rating"),
            _("Ratings"),
            ordered=True,
        )
    )
    report.charts.append(
        line_chart(
            "per-day",
            _("Ratings per day"),
            ask.per_day(),
            [(_("Good (4–5)"), "csat_good"), (_("Not good (1–3)"), lambda d: d.csat_answers - d.csat_good)],
        )
    )
    columns = [
        (lambda: _("Questions sent"), "int", lambda t: t.csat_sent),
        (lambda: _("Ratings"), "int", lambda t: t.csat_answers),
        (lambda: _("Satisfaction"), "pct", lambda t: t.csat_score),
        (lambda: _("Average rating"), "rating", lambda t: t.csat_average),
    ]
    agents_rows = [row for row in ask.rows() if row.get("csat_sent") or row.get("csat_answers")]
    report.tables.append(
        ask.dimension_table("by-agent", _("By agent"), "agent_id", ask.agent_names, columns, rows=agents_rows)
    )
    recent = (
        surveys.exclude(comment="").select_related("agent", "contact", "ticket").order_by("-answered_at")[:20]
    )
    report.tables.append(
        Table(
            "comments",
            _("Latest comments"),
            [
                Column(_("Day"), "date"),
                Column(_("Rating"), "int"),
                Column(_("Customer"), "text"),
                Column(_("Agent"), "text"),
                Column(_("Comment"), "text"),
            ],
            [
                [
                    s.answered_at.astimezone(services.zone(ask.company)).date(),
                    s.rating,
                    s.contact.full_name if s.contact else "–",
                    (s.agent.full_name or s.agent.email) if s.agent else "–",
                    s.comment,
                ]
                for s in recent
            ],
        )
    )
    return report


def sales(ask: Ask) -> Report:
    from apps.sales import services as sales_services
    from apps.sales.models import Deal, Stage

    report = Report()
    report.notes.append(
        _("Deals have no channel or team, so only the agent filter (the owner) is used here.")
    )
    t, p = ask.totals(channel=False, team=False), ask.totals(previous=True, channel=False, team=False)
    deals = ask.live_filter(
        Deal.objects.filter(company=ask.company), channel=None, team=None, agent="owner_id"
    )
    open_deals = deals.filter(status=Deal.Status.OPEN).select_related("stage")
    open_value = Decimal("0")
    weighted = Decimal("0")
    for deal in open_deals.only("value", "stage__probability"):
        open_value += deal.value or 0
        weighted += deal.weighted_value
    report.tiles = [
        tile(_("New deals"), t.deals_new, p.deals_new, good=""),
        tile(_("Won deals"), t.deals_won, p.deals_won),
        tile(_("Won value"), t.deals_won_value, p.deals_won_value, "money"),
        tile(_("Lost deals"), t.deals_lost, p.deals_lost, good="down"),
        tile(_("Win rate"), t.win_rate, p.win_rate, "pct", hint=_("Won of the deals closed"), pct=True),
        Tile(_("Open deals"), open_deals.count(), live=True, good=""),
        Tile(_("Open value"), open_value, "money", live=True, good=""),
        Tile(
            _("Weighted forecast"),
            weighted.quantize(Decimal("0.01")),
            "money",
            live=True,
            good="",
            hint=_("Value × chance of the stage"),
        ),
    ]
    report.charts.append(
        line_chart(
            "per-day",
            _("Deals per day"),
            services.by_day(ask.rows(channel=False, team=False), ask.start, ask.end),
            [(_("New"), "deals_new"), (_("Won"), "deals_won"), (_("Lost"), "deals_lost")],
        )
    )
    per_stage = {
        row["stage"]: row
        for row in open_deals.order_by().values("stage").annotate(n=Count("pk"), value=Sum("value"))
    }
    for pipeline in sales_services.pipelines(ask.company):
        stages = [
            s
            for s in Stage.objects.filter(pipeline=pipeline).order_by("sort_order", "id")
            if s.kind == Stage.Kind.OPEN
        ]
        chart = bar_chart(
            f"funnel-{pipeline.pk}",
            _("Open deals by stage: %(pipeline)s") % {"pipeline": pipeline.name},
            [(s.name, per_stage.get(s.pk, {}).get("n", 0)) for s in stages],
            _("Stage"),
            _("Open deals"),
            ordered=True,
        )
        chart.table.columns.append(Column(_("Value"), "money"))
        for row, stage in zip(chart.table.rows, stages, strict=True):
            row.append(per_stage.get(stage.pk, {}).get("value") or Decimal("0"))
        report.charts.append(chart)

    # Forecast: open deals by the month they should close
    today = services.local_today(ask.company)
    this_month = today.replace(day=1)
    months: dict = {}
    for deal in open_deals.only("value", "expected_close", "stage__probability"):
        if deal.expected_close is None:
            key = (2, None)
        elif deal.expected_close < this_month:
            key = (0, None)
        else:
            key = (1, deal.expected_close.replace(day=1))
        slot = months.setdefault(key, [0, Decimal("0"), Decimal("0")])
        slot[0] += 1
        slot[1] += deal.value or 0
        slot[2] += deal.weighted_value
    rows = []
    for (group, month), (n, value, weight) in sorted(
        months.items(), key=lambda kv: (kv[0][0], kv[0][1] or this_month)
    ):
        label = {0: _("Should have closed already"), 2: _("No close date")}.get(group) or f"{month:%B %Y}"
        rows.append([label, n, value, weight.quantize(Decimal("0.01"))])
    report.tables.append(
        Table(
            "forecast",
            _("Forecast by expected close month (open deals now)"),
            [
                Column(_("Month"), "text"),
                Column(_("Deals"), "int"),
                Column(_("Value"), "money"),
                Column(_("Weighted"), "money"),
            ],
            rows,
        )
    )
    reasons = (
        deals.filter(status=Deal.Status.LOST)
        .filter(ask.in_period("closed_at"))
        .order_by()
        .values_list("lost_reason")
        .annotate(n=Count("pk"), value=Sum("value"))
        .order_by("-n")
    )
    report.tables.append(
        Table(
            "lost-reasons",
            _("Why deals were lost"),
            [Column(_("Reason"), "text"), Column(_("Deals"), "int"), Column(_("Value"), "money")],
            [[reason or _("No reason given"), n, value or Decimal("0")] for reason, n, value in reasons],
        )
    )
    return report


def campaigns(ask: Ask) -> Report:
    from apps.campaigns.models import CampaignRecipient

    report = Report()
    report.notes.append(_("Campaigns have no agent or team, so only the channel filter is used here."))
    t, p = ask.totals(team=False), ask.totals(previous=True, team=False)
    if ask.where().agent_id is not None:
        t, p = Totals(), Totals()  # never an agent's numbers
    report.tiles = [
        tile(_("Sent"), t.campaign_sent, p.campaign_sent, good=""),
        tile(
            _("Delivered"),
            t.delivery_rate,
            p.delivery_rate,
            "pct",
            hint=f"{t.campaign_delivered:,}",
            pct=True,
        ),
        tile(_("Replied"), t.campaign_replied, p.campaign_replied),
        tile(_("Said no to messages"), t.campaign_opted_out, p.campaign_opted_out, good="down"),
        tile(_("Not sent"), t.campaign_failed, p.campaign_failed, good="down"),
    ]
    report.charts.append(
        line_chart(
            "per-day",
            _("Campaign messages per day"),
            services.by_day(ask.rows(team=False), ask.start, ask.end),
            [
                (_("Sent"), "campaign_sent"),
                (_("Delivered"), "campaign_delivered"),
                (_("Replied"), "campaign_replied"),
            ],
        )
    )
    recipients = ask.live_filter(
        CampaignRecipient.objects.filter(company=ask.company),
        channel="campaign__channel_account_id",
        team=None,
        agent=None,
    )
    numbers = {
        "sent": Count("pk", filter=ask.in_period("sent_at")),
        "delivered": Count("pk", filter=ask.in_period("delivered_at")),
        "failed": Count("pk", filter=Q(status=CampaignRecipient.Status.FAILED) & ask.in_period("updated_at")),
        "replied": Count("pk", filter=ask.in_period("replied_at")),
        "opted_out": Count("pk", filter=ask.in_period("opted_out_at")),
    }
    rows = []
    if ask.where().agent_id is None:
        grouped = (
            recipients.order_by()
            .values("campaign__name", "campaign__channel_account__name", "campaign__status")
            .annotate(**numbers)
        )
        from apps.campaigns.models import Campaign

        statuses = dict(Campaign.Status.choices)
        for row in grouped:
            if not any(row[name] for name in numbers):
                continue
            rows.append(
                [
                    row["campaign__name"],
                    row["campaign__channel_account__name"] or "–",
                    str(statuses.get(row["campaign__status"], row["campaign__status"])),
                    *(row[name] for name in numbers),
                ]
            )
    rows.sort(key=lambda r: r[3], reverse=True)
    report.tables.append(
        Table(
            "campaigns",
            _("Campaigns"),
            [
                Column(_("Campaign"), "text"),
                Column(_("Channel"), "text"),
                Column(_("Status"), "text"),
                Column(_("Sent"), "int"),
                Column(_("Delivered"), "int"),
                Column(_("Not sent"), "int"),
                Column(_("Replied"), "int"),
                Column(_("Said no to messages"), "int"),
            ],
            rows,
        )
    )
    return report
