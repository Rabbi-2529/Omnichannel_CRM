# Phase 9: Reports and dashboards

Reports show what happened in a company: conversations, channels, agents, response and resolution
times, tickets and SLA, satisfaction (CSAT), the deal funnel and forecast, and campaigns. Root has
its own platform reports: companies, usage and revenue. This phase also lets root set the
platform's **name, logo and browser tab icon**.

> **Honest status.** Every number is tested against counts made straight from the tables, and the
> pages were checked in the browser with the demo data. The PDF file is made by WeasyPrint only
> where it is installed (a Linux server with Pango). It is not installed on this Windows machine,
> so here "PDF" opens a print-ready page and the browser's "Save as PDF" makes the file. The
> WeasyPrint path itself is tested only with a stand-in module.

## Done when

| Goal | Status | How it is checked |
|---|---|---|
| Report numbers match counts from the raw tables | Done | `tests/test_reports.py::test_report_numbers_match_the_raw_tables`: conversations, replies, first-reply and resolve times, tickets and SLA, ratings, deals, campaign messages on known days, against counts made in the test itself |
| The same with every filter | Done | `test_filtered_numbers_match_the_raw_tables` (each channel, each agent, a team) |
| Stored daily numbers equal a fresh count; today is always live | Done | `test_stored_days_equal_a_fresh_count_and_today_is_always_live`, `test_a_day_counted_before_it_ended_is_counted_again` |
| Pages, Excel and root reports show the same numbers | Done | `test_report_pages_show_the_numbers_of_the_tables`, `test_excel_export_has_the_same_numbers`, `test_root_platform_reports_match_the_tables` |
| Seen in the browser | Done | See "Checked live" |

## How numbers are counted

- `apps/reports/services.py` counts every number from the real tables, per **company, day and
  slice** (channel × agent × team), and stores it in `DailyStat`. A day is a day in the **company's
  time zone**: a chat at 23:30 in Dhaka belongs to that day, not to the UTC day.
- **Today is never read from the table**: it is counted when a report opens, so today's numbers
  are exact to the second. Past days are read from `DailyStat`.
- Celery beat keeps stored days fresh:
  - `reports-hourly` (minute 5 of every hour): today and yesterday of every company;
  - `reports-nightly` (02:30, platform time zone): the last 35 days again, for late changes
    (a reopened conversation, a deal moved back, a rating given later).
  A day nobody counted yet, or one counted before it ended, is counted when a report needs it.
- Who a number belongs to:
  - new / resolved conversations, first replies, received messages: the conversation's agent and team;
  - replies sent: the agent who wrote them (internal notes never count);
  - tickets and SLA: the ticket's agent and team; SLA is counted on the day the ticket was resolved;
  - ratings: the agent the survey was about; "Satisfaction" = share of ratings that are 4 or 5;
  - deals: the owner (no channel or team, so the Sales report uses only the agent filter);
  - campaigns: the campaign's channel (no agent or team).
- A conversation that is reopened drops out of "resolved" until it is resolved again.

## Company reports (`/app/reports/`)

Tabs: **Overview**, **Conversations**, **Agents**, **Tickets and SLA**, **Satisfaction**, **Sales**,
**Campaigns**. A tab shows only if the plan has the feature (helpdesk, sales, campaigns).

- **Filters** in one row above everything: period (today, last 7 / 30 / 90 days, this month,
  last month, this year, dates I choose, at most 366 days), channel, team, agent. Choosing one
  shows the report at once. Every number is compared with the period just before of the same
  length (green = better, red = worse; "New conversations" is neither).
- **Live tiles** (marked "now") are numbers of right now, not of the period: open conversations,
  waiting for a reply, nobody assigned, open and late tickets, open deals, open value, weighted
  forecast.
- **Charts**: lines per day (hover or arrow keys show every series of a day), ranked bars. Every
  chart has **Show as table** with the same numbers. Chart colors are a fixed, color-blind-checked
  palette that works in light and dark mode (not the user's theme color).
- **Excel** (`?export=xlsx`): a Summary sheet (filters, every tile and its change) and one sheet
  per table. Durations are in minutes. **PDF** (`?export=pdf`): see "Honest status". Both need
  `reports.export` and are written to the audit log (`reports.exported`).
- **Permissions**: `reports.view_own` shows only your own numbers (agents; the agent filter is
  gone and campaigns are hidden), `reports.view_all` shows everyone's, `reports.export` adds the
  Excel and PDF buttons.
- **Dashboard**: a "Last 7 days" card (new, resolved, average first reply, satisfaction). It loads
  after the page and is updated by real-time events (`inbox.conversation`), never by polling.

## Root reports (`/root/reports/`, permission `root.reports.view`)

- Tiles: companies, paying companies, on trial, **monthly revenue**, new companies this month,
  messages this month.
- New companies per month and revenue booked per month (12 months), monthly revenue by plan,
  companies by status.
- **Usage this month** (DataTable): users, channels and contacts against the plan's limits,
  messages this month against the monthly limit, last message. The root company page now shows
  the same channel and message numbers (they were 0 before).
- Revenue comes from what root records on subscriptions (there are no payments yet): monthly
  revenue = every paid subscription running today, its price spread over its months; booked =
  the price of paid subscriptions that started that month. Trials are never revenue.
- Messages = sent and received in conversations plus campaign messages sent; notes don't count.
- Excel export of everything, including the usage table.

## Platform name and logo (root → Settings → Branding)

- **Brand name**: used in the menu, page titles, the login page and emails (empty = `BRAND_NAME`
  of the server settings).
- **Logo**: PNG, JPG, WebP or GIF up to 2 MB (SVG is refused: it can carry scripts). Shown in
  every panel's menu, on the login page, in emails (by its full address) and in the PDF report.
  A square logo sits next to the name; for a wide logo that already shows the name, turn on
  **"The logo already shows the name"** and the name is not written twice.
- **Browser tab icon** up to 512 KB (an .ico works too); empty = the logo, then the built-in icon.
- Replacing or removing a file deletes the old one. A company's own logo (company settings)
  still wins inside that company's panel and on its customer pages.
- Files are public (`media/platform/`), since the login page shows them before anyone logs in.

## Checked live (dev server, demo company, 14 Dec 2026)

- Root → Reports: 3 companies, 1 paying, 2 on trial, monthly revenue ৳4,500 (Growth), 21 messages
  this month; both month charts with tooltip; usage table (Demo Trading Ltd 21 / 30,000 messages).
- Root company page: channels 3 / 5 and messages 21 / 30,000 (were 0).
- As Fatema Owner (root "Log in as", dark mode): dashboard "Last 7 days" card; Overview for the
  last 30 days: 3 new, 1 resolved, 2 seconds first reply, 37 minutes to resolve, satisfaction 100 %
  (1 rating), same as counted from the database. Channel filter (SMS) narrowed every number;
  "Show as table" worked. Sales: open value ৳2,365,000 and weighted forecast ৳1,094,500, the same
  as the deal board. Tickets and SLA: 2 new, 2 open now, by priority and by category.
- Not checked live: a logo upload through the browser (tested in `tests/test_root_panel.py`), the
  Excel download, and the PDF print page.

## Files

- `apps/reports/` — `models.py` (`DailyStat`, `StatDay`), `services.py` (counting, rollup,
  reading), `builders.py` (what each report shows), `forms.py` (filters and periods), `views.py`,
  `exports.py` (Excel, PDF), `platform.py` (root numbers), `tasks.py`, `templatetags/reports.py`
- `apps/root/reports.py`, `templates/root/reports/`
- `templates/reports/` (page, tile, chart, table, print, dashboard card)
- `static/js/charts.js`, `static/js/report-print.js`, `static/css/report-print.css`, chart styles at
  the end of `static/css/app.css`
- Branding: `apps/core/models.py` (`PlatformSettings.logo`, `logo_has_name`, `favicon`),
  `apps/core/platform.py` (`brand()`), `templates/partials/brand_mark.html`, `apps/root/forms.py`
- Tests: `tests/test_reports.py`, branding tests in `tests/test_root_panel.py`
