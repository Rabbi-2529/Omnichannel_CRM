# Phase 12: Hardening, pilot and launch

The CRM is ready for a pilot. The security checklist is closed or its gaps are written down.
Backups are encrypted, and a monthly restore drill proves they work. A watch job reports trouble
on a System page and by email. Every company can download all its data. Pilot companies report
problems from inside the app, and root works through them on a fix list. Guides for agents,
company admins and the platform team are built into the app, in English and Bangla. A load test
found six real slowdowns, and all are fixed. Deploy files and a launch guide are included.

> **Honest status.** The two things that finish this phase can only be done by you:
> - **The pilot:** 2–3 real companies working 2 weeks with no blocking bug. The tools for it are
>   done (Root → Pilot, Fix list, "Report a problem").
> - **The full-size load test,** on a production-sized test server.
>
> Everything else below is covered by tests and was checked on the development PC. Nothing was
> sent to a real SMS gateway, Telegram, Meta, bKash or an email server. The load test used local
> stand-ins.

## Done when

| Goal | Status | How it is checked |
|---|---|---|
| The restore drill succeeded | **Done (dev)** | `manage.py restore_drill` and the System page: the newest backup was restored into a scratch database. All 88 tables and 104,973 rows matched, and the files were present. It runs by itself on the 2nd of every month. Tests: `tests/test_ops.py` |
| The pilot companies worked 2 weeks with no blocking bug | **Tools ready; the pilot is yours** | Root → **Pilot** counts each company's clean days (14). An open blocking report stops the count; fixing it starts the count again. **Ready to launch** turns green when at least 2 companies have passed, no blocking problem is open anywhere, no critical alert is open and a drill passed in the last 35 days. Tests: `tests/test_pilot.py` |

| Plan item | Where |
|---|---|
| Security checklist (§15) | [SECURITY.md](SECURITY.md): all 14 items, where each is done and which test proves it, plus the known gaps |
| Load test | [loadtest/README.md](../loadtest/README.md): Locust script, provider stand-in, seed command, results |
| Backup and restore drill | "Backups" below; [LAUNCH.md §3](LAUNCH.md) has the full restore for a lost server |
| Monitoring and alerts | "Monitoring" below; [LAUNCH.md §4](LAUNCH.md) |
| User guides and API docs | In the app at `/help/` (also `docs/guides/{en,bn}/`); the API reference stays at `/api/docs/` |
| Pilot, fix list, launch | "Pilot" below; [LAUNCH.md §6–7](LAUNCH.md) |

## Security (what Phase 12 added)

The full checklist is in [SECURITY.md](SECURITY.md). New in this phase:

- **Content Security Policy** on every page, with a nonce for our inline scripts
  (`apps/core/csp.py`). The browser reports refused scripts to `/csp-report/`, and the System
  page lists the last 7 days.
  - `CSP_REPORT_ONLY=True` reports without blocking, for a first look in production.
  - `Permissions-Policy` turns off the camera, microphone, location, payment and USB for our pages.
- **Uploads are checked by their content**, not by their name or the browser's word
  (`apps/core/filetypes.py`). Programs and scripts (`.exe`, `.bat`, `.js`, `.html`, `.svg`, …)
  are refused everywhere. A file is served with the type its bytes show, and never shown inline
  unless it is a picture, audio, video or PDF.
- **Private files** are served by the app after a permission check. In production nginx streams
  them through `X-Accel-Redirect` (`PRIVATE_MEDIA_ACCEL_PREFIX=/_private/`); the folder itself is
  never public.
- **Rate limits** (`apps/core/ratelimit.py`, Redis):
  - Repeated failures on webhooks and payment callbacks are cut off by address.
  - Problem reports: 20 an hour per person.
  - A socket that floods the server is closed, both on the app and the website chat.
- **`pip-audit`** runs in CI on every push and fails on any known vulnerability. Today it finds
  none.
- **Two fixes the load test found:**
  - A closed company with campaigns or deals could not be purged. `RESTRICT` now lets the
    company's own delete remove them.
  - Deleting a channel that campaigns used gave a server error. It now says to turn the channel
    off instead, so the campaign reports are kept.

## Your data (export)

- **Settings → Your data** (`/app/settings/data/`), with permission `company.export_data`
  ("Download all of the company's data"). Only the Owner has it by default.
- It makes one zip with:
  - contacts (numbers, emails, chat accounts) and accounts;
  - every conversation and message, with their files if asked;
  - deals, tickets, tasks and the timeline;
  - users, roles and teams.
- CSV files open in Excel with Bangla intact. Messages are JSON lines. A README explains every
  file.
- **Never included:** passwords, channel tokens or API keys.
- The zip is made in the background, and the page and a notification update live when it is
  ready. It is kept 7 days, then removed. Asking for and downloading an export go into the audit
  log.
- **Root:** the company page has an export card. The close dialog offers to make an export first
  (ticked by default), so a leaving company gets its data.

## Backups and the restore drill

- `manage.py backup` (nightly at 01:40, or **Back up now** on the System page):
  - `pg_dump` of the database, the media files and the private files, in one stream.
  - **Encrypted with AES-256-GCM** under `BACKUP_ENCRYPTION_KEY`. No key means no backup: an
    unencrypted backup is never written.
  - `BACKUP_UPLOAD_COMMAND` copies each file off the server (for example `rclone copy`).
    `BACKUP_PRUNE_COMMAND` removes old copies there.
  - Local copies are kept `BACKUP_KEEP_DAYS` days (30; 14 in the production example).
- `manage.py restore_drill` (2nd of each month at 04:20, or **Run a restore drill**):
  - Decrypts the newest backup and restores it into a scratch database.
  - Counts every table against a count taken while the backup was made, and checks the files.
  - Drops the scratch database.
- **A bug found while testing, now fixed:** the drill could fail at random on a good backup.
  The zero padding at the end of a tar stream that the reader had not read yet was taken for
  "data after the archive" (whether any was left depended on where the encrypted chunks split
  the file). Now only non-zero data after the archive is refused, and the whole file is still
  read, so a cut-off file still fails
  (`test_drill_accepts_tar_padding_but_not_data_after_the_archive`).
- `manage.py backup_decrypt <file> <folder>` is for a real restore. The steps are in
  [LAUNCH.md §3](LAUNCH.md).
- The System page lists every backup and drill: size, contents, off-site status, duration and
  who started it. The list updates live.

## Monitoring

- **Root → System** (`/root/system/`):
  - Permission `root.system.view` to look, `root.system.manage` to start backups and drills.
    Super Admin has both.
  - **Checks:** database, Redis, a worker for each live queue (it must have taken a job in the
    last 5 minutes), each queue's length, free disk and memory, the last backup, its off-site
    copy and the last restore drill.
- **The watch job** (Celery beat, every 5 minutes):
  - It opens an alert when a check fails and closes it when the check passes again.
  - Critical alerts are emailed to every root user with `root.system.view`. Warnings are emailed
    too if `ALERT_EMAIL_WARNINGS=True`.
  - The System page updates live.
- **Limits:**
  - `ALERT_DISK_FREE_PERCENT` 15
  - `ALERT_MEMORY_FREE_PERCENT` 10
  - `ALERT_BACKUP_HOURS` 26
  - `ALERT_DRILL_DAYS` 35
  - `ALERT_QUEUE_<NAME>`: waiting jobs per queue
- Errors go to Sentry when `SENTRY_DSN` is set. Flower shows the workers in production (on
  127.0.0.1:5555 only; reach it through an SSH tunnel).

## Pilot and the fix list

- **Report a problem**, in every user's menu and on the Help page:
  - Kind: something does not work, an idea, or a question.
  - For problems, how bad it is: *I cannot do my work* (blocking), *It works, but badly*, or
    *Small thing*.
  - The page the person was on and the browser are added for them.
  - A blocking report tells the platform team at once, live and by email.
- **My reports** (`/app/my-reports/`) shows the company's reports and the platform team's
  answers. It updates live.
- **Root → Fix list** (`/root/fix-list/`, permission `root.feedback.manage`):
  - Filters: open, new, being fixed, fixed, closed with no change, all.
  - Counters for open, blocking-open and fixed in the last 7 days.
  - Each report shows its company's other reports.
  - **Save and tell the reporter** changes the status and sends the answer. The reporter gets a
    notification, and their My reports page changes live.
- **Root → Pilot** (`/root/pilot/`):
  - Add a company with a contact person and notes.
  - It shows each company's clean days, open reports, active users in the last 7 days and
    messages.
  - A company with no messages does not count: a pilot only counts real work.
  - You can end and resume a pilot.
  - The launch checklist turns green when it is safe to launch.

## Help and guides

- `/help/` has guides for agents and company admins, plus the API docs. Root also sees the guide
  for the platform team.
- Each guide is written in English and in Bangla (`docs/guides/{en,bn}/*.md`), with a table of
  contents. It is shown in the user's language.

## Load test

See [loadtest/README.md](../loadtest/README.md). In short:

- A scaled-down run on this PC (30 agents, 10 messages a second, a 2,000-recipient campaign)
  found six slowdowns. All are fixed:
  - Who gets the new-message alert: 148 → 35 queries per message.
  - A new Redis connection for every real-time event (it would have run out of ports at
    50 a second): now one shared connection.
  - Every socket's database calls shared one thread: 30 agents connecting went from 3.5 s to
    0.6 s.
  - A new TLS certificate store for every provider call: 500 ms → 0.1 ms. 1,000 personal SMS now
    take 22–27 s instead of about 8 minutes.
  - The purge and channel-delete bugs above.
  - The development database ran without a connection pool (`DB_POOL=True` now matches
    production).
- One incoming message now costs about 110–150 ms, down from 0.8–0.9 s. Webhooks answer in
  120–180 ms median with 0 errors.
- **The full target is not proven yet:** 200 agents, 50 messages a second and a 10,000-recipient
  campaign at once. At about 55 ms of CPU per message, 50 a second needs about 3 cores for
  incoming messages alone.
  - Plan an 8 vCPU server, or PostgreSQL on its own server.
  - Run the same test there before launch.
- Tools:
  - `manage.py loadtest_seed` makes Load Test Ltd with logged-in agents, contacts and a draft
    campaign. `--remove` deletes all of it. It refuses to run in production without
    `--i-know-this-is-not-live`.
  - `loadtest/provider_stub.py` stands in for Telegram and the SMS API.
  - `loadtest/locustfile.py` runs agents with live sockets, customers writing in and the
    campaign launch.

## Deploy files

`deploy/` has:

- `gunicorn.conf.py`: Uvicorn workers for HTTP and WebSockets.
- `nginx/crm.conf`:
  - TLS and WebSockets.
  - Static files with long caching.
  - Media files with a sandbox CSP.
  - Private files only through `X-Accel-Redirect`.
- `systemd/`:
  - Web.
  - Live worker for inbound, outbound and default.
  - Bulk worker for campaigns and imports, so a big campaign never slows the inbox.
  - Beat and Flower, under one `crm.target`.
- `crm.env.example`: every production setting, explained.

[LAUNCH.md](LAUNCH.md) covers server setup, deploys, restores, monitoring, the load test, the
pilot and launch day.

## New settings

| Setting | Default | What it does |
|---|---|---|
| `CSP_ENABLED`, `CSP_REPORT_ONLY` | True, False | Content Security Policy on, and whether it only reports |
| `PRIVATE_MEDIA_ACCEL_PREFIX` | empty | `/_private/` behind nginx: the app checks the permission, nginx sends the file |
| `MEDIA_ROOT` | `media/` | Where uploaded files live (production: `/srv/crm/data/media`) |
| `BACKUP_ENCRYPTION_KEY` | empty | Required for any backup. Keep a copy away from the server: without it no backup can be read |
| `BACKUP_ENABLED` | on when a key is set | The nightly backup |
| `BACKUP_DIR`, `BACKUP_KEEP_DAYS` | `backups/`, 30 | Local copies |
| `BACKUP_UPLOAD_COMMAND`, `BACKUP_PRUNE_COMMAND` | empty | Copy each backup off the server, and prune old ones there |
| `BACKUP_PG_PREFIX`, `BACKUP_PG_HOST`, `BACKUP_PG_PORT` | empty | Run `pg_dump`/`pg_restore` another way (for example inside Docker) |
| `ALERT_*` | see "Monitoring" | Alert limits |
| `DB_POOL`, `DB_POOL_MIN`, `DB_POOL_MAX` | False, 2, 10 | psycopg connection pool in development (production always uses one) |
| `WEB_WORKERS`, `WORKER_LIVE_CONCURRENCY`, `WORKER_BULK_CONCURRENCY` | 4, 8, 2 | Process counts (in `deploy/crm.env.example`) |

## Checked live (development PC)

- Report a problem → it appeared on My reports at once → it arrived on root's Fix list with the
  page and browser.
- Settings → Your data → Make a data export:
  - The "ready" notification and the list both updated live within a second.
  - The download is a real zip (`billing-check-ltd-data-<date>.zip`, sent as an attachment,
    `no-store`).
- Help in English and Bangla: the admin guide with its contents, and the Bangla menus.
- System page:
  - **Back up now** → 6.8 MB, 88 tables, 2.7 s. The list and "Last backup" changed live.
  - The restore drill passed (all rows matched).
  - "Blocked by the content policy": nothing was blocked.
  - It correctly warns that this PC's disk is only 6 % free and that backups are not copied off
    the machine.
- No CSP refusals in the browser console on any page checked.

## Tests

`tests/test_ops.py`, `tests/test_pilot.py` and `tests/test_security.py` are new. Load-test fixes
added tests to `test_inbox.py`, `test_realtime.py`, `test_live_chat.py`, `test_campaigns.py` and
`test_root_panel.py`.

- **The last full run:** 648 passed, 1 failed, 1 skipped (6 min 46 s).
  - The failure: the isolation check did not know the new Help guide URL, which takes a guide
    name, not a company's row. It is now listed with its reason, and `test_isolation.py` passes
    (124).
  - The skipped test is the real backup and restore drill, which needs `pg_dump`. Run with
    `BACKUP_PG_PREFIX` through the Postgres container, it passes, together with the new padding
    test (`test_ops.py`: 36 passed).
- **Tests no longer leak a language:** a request as a Bangla user left Bangla switched on for the
  next test. A fixture in `tests/conftest.py` now resets the language and timezone after every
  test. Production was not affected, because `LocaleMiddleware` sets the language on every
  request.

Other checks:

- `ruff check` and `ruff format --check` are clean.
- `manage.py check`, and `check --deploy` with production settings: no issues.
- `makemigrations --check`: no changes.
- `spectacular --validate --fail-on-warn`: no warnings.
- `pip-audit`: no known vulnerabilities.
- Bangla: every string translated.

## For you to do before launch

1. Rent the production server and a test server.
2. Follow [LAUNCH.md](LAUNCH.md) §1:
   - Make the keys.
   - Keep `BACKUP_ENCRYPTION_KEY` and `FIELD_ENCRYPTION_KEY` somewhere safe, away from the
     server.
   - Set `BACKUP_UPLOAD_COMMAND`.
3. Run the full load test on the test server (§5).
4. Start the pilot with 2–3 companies (§6). Watch the Fix list, and launch when Root → Pilot says
   **Ready to launch** (§7).
