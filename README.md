# Omnichannel CRM

One inbox for website chat, WhatsApp, Messenger, Instagram, Telegram, SMS and email, with contacts,
deals, tickets, campaigns and reports. Built with Python 3.12 and Django 5.2.

Three account levels: **Root** (the platform) creates **Companies**; each company's owner and
admins create that company's **Users**. Companies never see each other's data.

- Full plan: [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md)
- What Phase 1 built, and how the pieces fit: [docs/PHASE_1.md](docs/PHASE_1.md)
- Phase 2, the root panel (companies, plans, log in as, settings, audit log): [docs/PHASE_2.md](docs/PHASE_2.md)
- Phase 3, company admin (profile, business hours, users and seats, roles with a permission grid, teams): [docs/PHASE_3.md](docs/PHASE_3.md)
- Phase 4, contacts and CRM base (contacts, accounts, tasks, timeline, import/export, duplicates and merge): [docs/PHASE_4.md](docs/PHASE_4.md)
- Phase 5, unified inbox (website chat, SMS, email, assignment, real-time composer, themed calendar): [docs/PHASE_5.md](docs/PHASE_5.md)
- Phase 6, WhatsApp, Messenger, Instagram and Telegram (setup, window rules; tested with mocks only so far): [docs/PHASE_6.md](docs/PHASE_6.md)
- Phase 7, sales pipeline and helpdesk (deals board, tickets, SLA in business hours, customer ratings): [docs/PHASE_7.md](docs/PHASE_7.md)
- Phase 8, campaigns and automation (SMS / email / WhatsApp campaigns, opt-out, rules, webhooks, menu bot): [docs/PHASE_8.md](docs/PHASE_8.md)
- Phase 9, reports and dashboards (daily numbers, company and root reports, Excel / PDF, platform name and logo set by root): [docs/PHASE_9.md](docs/PHASE_9.md)
- Phase 10, billing and subscriptions (plan limits everywhere, invoices, bKash / SSLCommerz, manual payments, reminders, grace days, expiry): [docs/PHASE_10.md](docs/PHASE_10.md)
- Phase 11, public API and outgoing webhooks (API keys with scopes, contacts / conversations / messages / deals / tickets, rate limits, OpenAPI docs at `/api/docs/`, signed webhooks with retries and a live delivery log, example scripts in `examples/`): [docs/PHASE_11.md](docs/PHASE_11.md)
- Phase 12, hardening, pilot and launch (security checklist, content security policy, encrypted backups with a monthly restore drill, System page and alerts, data export, problem reports and the fix list, pilot tracking, guides in English and Bangla, load test, deploy files): [docs/PHASE_12.md](docs/PHASE_12.md). Before going live: [docs/SECURITY.md](docs/SECURITY.md), [docs/LAUNCH.md](docs/LAUNCH.md), [loadtest/README.md](loadtest/README.md)

## What you need

- Python 3.12
- Docker Desktop (runs PostgreSQL 16 and Redis 7 for development)
- Node.js, only to update the vendored front-end files (`static/vendor` is committed)

## First run on Windows (PowerShell)

```powershell
docker compose up -d
```

```powershell
py -3.12 -m venv .venv
```

```powershell
.venv\Scripts\pip install -r requirements\dev.txt
```

```powershell
Copy-Item .env.example .env
```

Then open `.env` and set:

- `SECRET_KEY`: any long random text
- `FIELD_ENCRYPTION_KEY`: make one with the command below

```powershell
.venv\Scripts\python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

```powershell
.venv\Scripts\python manage.py migrate
```

Create the first root user (you choose the password):

```powershell
.venv\Scripts\python manage.py create_root_user --email you@example.com --name "Your Name"
```

Optional demo data: a root user, a demo company and four company users, all with the
`DEMO_PASSWORD` from `.env`. It runs only when `DEBUG=True`.

```powershell
.venv\Scripts\python manage.py seed_demo
```

Start the web server (HTTP and WebSocket in one process, thanks to Daphne):

```powershell
.venv\Scripts\python manage.py runserver 8100
```

Open http://localhost:8100. Root users land on `/root/`, company users on `/app/`.

Background jobs, each in its own terminal (`-P solo` because Celery's default pool does not work on Windows):

```powershell
.venv\Scripts\celery -A config worker -l info -P solo -Q default,inbound,outbound,campaigns,imports
```

```powershell
.venv\Scripts\celery -A config beat -l info
```

The beat process runs the presence sweep every 30 seconds (marks users offline when their browser
vanished without saying goodbye). Without it, everything else still works.

## Real time

Every logged-in tab keeps one WebSocket open at `/ws/app/`. The server pushes events the moment
they happen; the browser never polls. If the connection drops, the browser reconnects by itself
and asks for what it missed. The dot next to the bell shows the connection state.

As a company user with `DEBUG=True`, the dashboard has a **Test real-time** button that sends you a
notification over the socket. Open two browser windows to watch it arrive in both.

## Appearance

The palette button in the top bar opens the **Appearance** panel: light, dark or system mode, an
accent color (12 presets or any color), a dark, light or colored sidebar, and corner shape. The
whole app recolors at once. Each person's choice is saved to their account and reaches their
other open tabs and devices over the WebSocket.

Anyone with the **Company settings** permission (owners by default) can press **Use for the whole
company**: that look becomes the company default and changes at once on every colleague's open
page, except for choices someone made for themselves. The platform default is `THEME_DEFAULTS`
in `config/settings/base.py` (or `THEME_MODE`, `THEME_COLOR`, `THEME_SIDEBAR`, `THEME_RADIUS` in
`.env`).

## Tests and checks

The tests use the PostgreSQL from `docker compose` (they create and drop their own `test_` database).
Redis is not needed for tests.

```powershell
.venv\Scripts\pytest
```

```powershell
.venv\Scripts\ruff check .
```

```powershell
.venv\Scripts\ruff format .
```

CI (`.github/workflows/ci.yml`) also checks migrations, translations and the production settings.

## Translations (English and Bangla)

GNU gettext is not needed. After changing any text in templates or code:

```powershell
.venv\Scripts\python scripts\i18n.py extract
```

Translate the new entries in `locale/bn/LC_MESSAGES/django.po`, then:

```powershell
.venv\Scripts\python scripts\i18n.py compile
```

`python scripts/i18n.py check` fails when a string has no translation (CI runs it).

## Updating front-end libraries

```powershell
npm install
```

```powershell
npm run vendor
```

This copies Tabler, Tabler Icons (only the font files the CSS needs), HTMX, Alpine.js, jQuery, Select2 (with its Bootstrap 5 theme and Bangla texts) and DataTables (Bootstrap 5 styling and Responsive) into `static/vendor`.

Every `<select class="form-select">` in the panels becomes a Select2 box and every `<table data-datatable>` a DataTable; see the comment at the top of `static/js/ui.js` and [docs/PHASE_2.md](docs/PHASE_2.md#select2-and-datatables).

## Ports used in development

| Service | Port |
|---|---|
| Django (`runserver`) | 8100 |
| PostgreSQL (Docker) | 5433 |
| Redis (Docker) | 6380 |

The non-default ports keep clear of other PostgreSQL, Redis or web servers on the same machine.

## Production in short

`DJANGO_SETTINGS_MODULE=config.settings.prod`, `DEBUG=False`, real secrets in the environment.
The app refuses to start without `SECRET_KEY`, `DATABASE_URL`, `REDIS_URL`, `FIELD_ENCRYPTION_KEY`
and `ALLOWED_HOSTS`. Run Gunicorn with Uvicorn workers behind Nginx (with the WebSocket upgrade
headers), plus the Celery worker and beat. Details: section 17 of the plan.

Contact imports and their error files are kept in `PRIVATE_MEDIA_ROOT` (default `private_media/`)
and handed out only by the app after a permission check: never let Nginx serve that folder.
