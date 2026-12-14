# Security checklist (status at launch)

The checklist of docs/PROJECT_PLAN.md §15, item by item: what is in place, where, and what checks
it. Phase 12 closed the gaps that were left. Look at this page again before each release.

| # | Item | Status | Where | Checked by |
|---|---|---|---|---|
| 1 | No data leaks between companies; UUIDs in every URL | Done | `TenantModel`, `for_company()`, `@company_required` | `tests/test_isolation.py`: every URL with an id, opened by another company's user, must answer 404 (the test fails when a new URL has no case) |
| 2 | Argon2 passwords, password rules, lockout after 5 failed logins, two-factor login for root | Done | `PASSWORD_HASHERS`, `AUTH_PASSWORD_VALIDATORS`, django-axes (`AXES_FAILURE_LIMIT = 5`), `REQUIRE_2FA_FOR_ROOT` | `tests/test_auth.py`, `tests/test_root_panel.py` |
| 3 | Secure, HttpOnly, SameSite cookies; session timeout; "log out other devices"; sessions end when a user is deactivated or the company is suspended | Done | `config/settings/{base,prod}.py`, `SESSION_COOKIE_AGE` (12 h), Profile → "Log them out", `company_access_problem()` checked on every request and every socket | `tests/test_auth.py`, `tests/test_realtime.py` (a deactivated user or a suspended company is logged out live) |
| 4 | CSRF on every form; webhooks CSRF-exempt but signed | Done | Meta `X-Hub-Signature-256` (HMAC), Telegram secret token, payment IPNs re-checked with the gateway's own API, our outgoing API webhooks signed (`X-Webhook-Signature`, HMAC-SHA256 with a timestamp). SMS has no incoming hook (outgoing only) and email is fetched by IMAP, so no other hook exists | `tests/test_channels.py`, `tests/test_billing.py`, `tests/test_webhooks.py` |
| 5 | Channel tokens and passwords encrypted; key rotation | Done | `apps/core/crypto.py` (Fernet; several keys in `FIELD_ENCRYPTION_KEY` = rotation, the first one encrypts) | `tests/test_core.py` |
| 6 | Incoming email HTML cleaned; user text escaped | Done | `nh3` in `apps/channels/adapters/email.py`; email HTML shown in a sandboxed frame; Django auto-escaping; the widget escapes every text before it builds HTML (`escapeHtml`) | `tests/test_channels.py`, `tests/test_security.py` |
| 7 | Uploads: size and type limits, type from the content; private files only after a permission check | Done (Phase 12) | `apps/core/filetypes.py` (content sniffing), `apps/core/files.py` (`X-Accel-Redirect` to Nginx's `internal` `/_private/`), `INBOX_MAX_UPLOAD_MB` | `tests/test_security.py` |
| 8 | Rate limits on login, API, widget messages and webhooks | Done (Phase 12) | axes (login), `API_RATE_LIMIT` (per key), widget and app sockets (messages per window), webhooks (`apps/core/ratelimit.py`: failed signatures per IP), CSP reports, problem reports | `tests/test_auth.py` (lockout), `tests/test_api.py`, `tests/test_security.py`, `tests/test_realtime.py` and `tests/test_live_chat.py` (a flooding socket is closed) |
| 9 | Audit log for log-in-as, roles and permissions, exports, deletes, settings, billing | Done | `apps/core/audit.py` (`ACTION_LABELS` lists every action); Phase 12 added exports, backups, restore drills, problem reports and pilots | the tests of each feature check its audit line |
| 10 | Security headers: HSTS, CSP, X-Frame-Options; the widget only on the company's websites | Done (CSP in Phase 12) | `prod.py` (HSTS 30 days at first), `apps/core/csp.py` (nonce per page, report-uri), `X_FRAME_OPTIONS = "DENY"`, widget frame: `frame-ancestors` = the company's listed websites | `tests/test_security.py`, `tests/test_live_chat.py` |
| 11 | `manage.py check --deploy` and `pip-audit` in CI | Done (`pip-audit` in Phase 12) | `.github/workflows/ci.yml` | CI; `pip-audit` found no known vulnerabilities on 2026-12-14 |
| 12 | Daily encrypted backups of database and files, kept off the server; a restore test every month | Done (Phase 12) | `apps/ops/backups.py` (AES-256-GCM, `BACKUP_UPLOAD_COMMAND` copies each one off the server), restore drill on the 2nd of every month, alerts when a backup or drill is late | `tests/test_ops.py`; a real backup + drill of the development database passed on 2026-12-14 |
| 13 | Company close: export offered, data removed after 30 days | Done (export in Phase 12) | root's close dialog offers the export (ticked); company owners download everything in Settings → Your data; `purge_closed_companies` removes rows **and files** after the retention days | `tests/test_ops.py`, `tests/test_root_panel.py` |
| 14 | Platform policies and data protection: opt-outs, consent for campaigns | Done | STOP / Bangla stop words, opt-out list skipped by every campaign, one-click unsubscribe header on campaign emails, WhatsApp templates only outside the 24-hour window | `tests/test_campaigns.py` |

## Known gaps (accepted for launch)

- **CSP `'unsafe-eval'` in `script-src`.** Alpine.js evaluates its `x-…` expressions. Every
  script still needs this site or the page's nonce, so injected `<script>` tags are blocked; the
  way out later is Alpine's CSP build (expressions moved into `Alpine.data`).
- **CSP `'unsafe-inline'` in `style-src`.** The theme colours and Select2 set inline styles.
  Styles cannot run code.
- **A chat widget with no websites listed may be framed by any website.** That is how a company
  tries it out; the widget settings say so ("Empty = any website"). Ask pilot companies to list their websites.
- **No outside penetration test yet.** Book one after the pilot, before many companies join.

## Before each release

1. CI green: tests, `check --deploy`, `pip-audit`, translations.
2. A new URL with an id → a case in `tests/test_isolation.py`.
3. A new upload → `apps/core/filetypes.py`; a new private file → `apps/core/files.py`.
4. A new provider webhook → signature check + `ratelimit` on failures.
5. A new admin action → an `audit.log(...)` line and a label in `ACTION_LABELS`.
