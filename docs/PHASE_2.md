# Phase 2: Root panel

Phase 2 gives root staff everything they need to run the platform: companies and their owners,
plans, subscriptions, "log in as", root staff and roles, platform settings and the audit log.
Every root page updates by itself when something changes (WebSocket push, no polling).

## Done when

| Goal | How it is checked |
|---|---|
| Root creates a company → the owner gets the welcome email → sets a password → lands in `/app/` | `tests/test_root_panel.py::test_done_when_company_owner_flow`, checked in the browser |
| "Log in as" shows the red bar, blocks the user's password/2FA pages and is audited | `tests/test_root_panel.py::test_login_as_and_return` and the tests after it |
| No company user can open any root page | `tests/test_isolation.py::test_company_users_cannot_open_any_root_url` |

## Pages (`/root/`)

| Page | Permission | What it does |
|---|---|---|
| Dashboard | `root.dashboard` | Companies by status, trials and paid subscriptions ending in 7 days, newest companies, root team online |
| Companies | `root.companies.view` | Table with status tabs, plan filter and search (name, short name, email, phone, owner email) |
| Create company | `root.companies.create` | Company, plan (trial days or paid-until date, own user limit) and owner in one form. The owner gets an invite link (recommended) or a password root types (changed at first login) |
| Company page | `root.companies.view` | Plan, subscription, usage, users, subscription history, recent activity |
| Edit / Plan and limits / Subscription | `root.companies.edit` | Details and logo; another plan and own limits; set a trial or paid period, or "+30 days" / "+1 year" |
| Resend invite / reset link | `root.companies.edit` | Invited user: a new invite link. Active user: a password reset link |
| Suspend / Activate | `root.companies.suspend` | Suspend logs everyone out at once; activate puts the company back to trial or active |
| Close / Restore | `root.companies.close` | Close = soft delete: data is kept for the set number of days (default 30), then a daily job deletes it |
| Log in as | `root.companies.login_as` | See below |
| Plans | `root.plans.manage` | Create, edit, disable (companies on it keep it), features and limits |
| Root staff and Root roles | `root.staff.manage` | Invite root staff, change their role, deactivate; custom root roles. The last active Super Admin cannot lose the role or be deactivated, and nobody can deactivate themselves |
| Settings | `root.settings.manage` | Brand name, support contacts, SMTP (with a test email), default SMS API, trial days for new companies, days to keep a closed company |
| Audit log | `root.audit.view` | Everything important, filterable by type, company, dates and text |

The Support root role can look at companies and the audit log but change nothing.

## How the pieces fit

### Services

`apps/companies/services.py` does the work; views only check permissions and forms:
`create_company`, `update_company`, `change_plan`, `set_subscription`, `set_company_status`,
`reactivate_company`, `expire_due_subscriptions`, `purge_closed_companies`. Every change is
written to the audit log and pushed to open pages (`root.companies.changed` to root,
`company.changed` to the company's own users).

### Scheduled jobs (Celery beat)

| Job | When | What |
|---|---|---|
| `expire-subscriptions` | every hour | A subscription past its end date and its grace days → company Expired, users logged out |
| `purge-closed-companies` | every day | Companies closed longer than the retention days are deleted with all their data; the audit log keeps a line |

### Log in as

- Root presses "Log in as" on a user of an active company. The session becomes that user's;
  the root user's id is kept in the session (`impersonator_id`).
- A red bar on every page: "You are logged in as X (Company Y)" and **Return to root**.
  "Log out" also returns to root.
- While logged in as someone, their password change, two-factor setup/removal and
  "log out other devices" are blocked.
- Every audit entry made in that session carries the root user as `impersonator`; start and end
  are audited too. The user does not show as online, and no login is recorded as theirs.
- If the root user is deactivated or loses the permission, the session ends at once.
- Back in root, root's two-factor login still counts; no new code is needed.

### Platform settings

- `core.PlatformSettings` is one row. `core.platform` reads it with a 5-minute cache that holds
  **no secrets**; the SMTP password and SMS API key are stored encrypted and never sent back to the
  browser (an empty field keeps the saved value; a checkbox removes it).
- Emails use the brand name, "from" address and SMTP server set here, or the server's `.env`
  settings when they are empty.

### Select2 and DataTables

- Every `<select class="form-select">` in the panels is a Select2 box (searchable when it has more
  than 8 options; `data-no-select2` opts out). Select2 changes are also sent as normal `change`
  events, so Alpine and forms work as before.
- Lists are DataTables. Big lists load their rows from the server
  (`apps/core/datatables.py`: paging, sorting and search in the database, rows rendered from a
  Django template so they stay translated and escaped). Short lists on a page use their own rows.
- `<table data-datatable data-source=… data-filters="#form" data-search="#input"
  data-rt-reload="event.type">`: filters are kept in the address bar, and the table reloads its
  current page when the real-time event arrives. See the comment at the top of `static/js/ui.js`.

### Live regions

Parts of a page marked `<div id="…" data-rt-refresh="event.type">` reload themselves from the
server when that event arrives (and after a reconnect). Messages ("Saved.") are never used up by
these reloads.

## Files

- `apps/root/`: `companies.py`, `plans.py`, `staff.py`, `system.py` (settings, audit log), `views.py` (dashboard), `forms.py`, `urls.py`
- `apps/accounts/impersonation.py`, `apps/accounts/middleware.py` (log in as)
- `apps/companies/services.py`, `apps/companies/tasks.py`
- `apps/core/platform.py`, `apps/core/datatables.py`, `apps/core/choices.py`
- `templates/root/…`, `templates/partials/{field,choice_cards,form_fields,impersonation_bar,pagination}.html`
- `static/js/ui.js` (Select2, DataTables), `static/js/app.js` (live regions, confirm buttons)
- `tests/test_root_panel.py`

## Next: Phase 3

Users, roles and teams inside a company.
