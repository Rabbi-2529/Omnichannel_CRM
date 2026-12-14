# Phase 1: Foundation

Phase 1 builds what every later module stands on: settings, the three account levels, login
security, roles and permissions, keeping companies apart, and the real-time connection.
There are no CRM screens yet (inbox, contacts and the rest come in phases 2 to 12).

## Done when

| Goal | How it is checked |
|---|---|
| Root logs in and lands on `/root/` | `tests/test_access.py`, `tests/test_auth.py::test_root_must_set_up_two_factor` |
| A seeded company user logs in and lands on `/app/` | `tests/test_auth.py::test_company_user_logs_in_to_app`, `seed_demo` |
| Cross-company tests exist and run in CI | `tests/test_isolation.py`, `tests/test_tenancy.py`, `tests/test_realtime.py::test_other_company_hears_nothing`, `.github/workflows/ci.yml` |

## How the pieces fit

### Account levels

- `accounts.User` has a `level`: **root** (no company) or **company** (exactly one company).
  A database constraint keeps the two consistent. Email is the login and is stored in lower case.
- `companies.Company` → `CompanySettings` (business hours, auto-assign, 2FA rule) and `Subscription` (on a `Plan`).
- `companies.services.create_company()` creates, in one transaction: the company, its settings,
  the subscription, the four default roles, the owner, the "Support" team, an audit entry,
  and the welcome or invitation email (sent after the commit).
- Root staff use `/root/`; company users use `/app/`. Each is sent to its own panel.

### Keeping companies apart

- Every company-owned table inherits `core.models.TenantModel` (`company` + `public_id` UUID).
- Read with `Model.objects.for_company(request.company)`. Passing `None` raises, so a bug
  cannot return every company's rows.
- Forms inherit `core.forms.TenantModelForm`: every dropdown only lists the company's own rows,
  and saving a row of another company raises.
- Single objects: `core.shortcuts.get_for_company_or_404()`. Another company's row is a **404**, never 403.
- URLs use `public_id` (UUID), never the numeric id.
- `tests/test_isolation.py` lists every URL that takes an ID and **fails when a new one has no
  cross-company case**. Add the case when you add the URL.

### Roles and permissions

- Permission codes are defined in code (`apps/rbac/permissions.py`) and copied to the database
  after every `migrate` (or `python manage.py sync_permissions`).
- Default company roles: Owner, Admin, Manager, Agent. Root roles: Super Admin, Support.
- Views: `@require_perm("contacts.export")` or `PermRequiredMixin`. Templates: `{% if user|can:"contacts.export" %}`.
- Menus (`apps/core/menus.py`) hide items the user cannot use and items whose page does not exist yet.
- Nobody can give a role higher than their own; ownership is transferred, never assigned.

### Login security

- Argon2 password hashes; Django's password rules.
- 5 wrong passwords for one email from one IP → locked for 15 minutes (django-axes).
- Two-factor login with any authenticator app (TOTP). Required for root users
  (`REQUIRE_2FA_FOR_ROOT`) and, per company, for its users when the company turns it on.
  5 wrong codes → back to the login page. django-otp slows down repeated guesses.
- Invitations: one-time link, 72 hours, only the newest link works. Password reset: 2 hours.
- `must_change_password` (when root typed the owner's first password) forces a change before anything else.
- "Log out other devices" bumps `session_version`, which invalidates every other session.
- Every login, logout, failure, block and lockout is stored in `LoginLog`. Important changes go to `AuditLog`.
- A suspended, expired or closed company, or a deactivated user, is logged out **at once**:
  open browser tabs receive `force_logout` over the WebSocket.

### Real time (WebSocket, no polling)

```
browser tab ──WebSocket /ws/app/──► AppConsumer ──► groups: user_<id>, co_<company id> (or root)
                                         ▲
Django code: push_to_user / push_to_company ──► Redis channel layer (after the DB commit)
```

- One socket per tab. Authentication uses the normal Django session cookie; foreign origins are refused.
- **Heartbeat:** the browser pings every 25 s; no pong within 10 s → it reconnects.
- **Reconnect:** 1 s, 2 s, 4 s … up to 30 s with jitter; at once when the network returns or the tab is shown again.
- **No lost events:** after every (re)connect the browser sends `sync` with the last notification id
  it has; the server answers with everything newer.
- **Presence:** Redis sorted sets (`presence:co:<id>`) count each tab; a user is online while any tab is.
  Celery beat runs `presence_sweep` every 30 s to clear tabs that vanished without closing.
- **Session check:** when a user, their company or their session changes, every socket of that
  user or company re-checks its session and logs out if it is no longer valid.
- Events today: `hello`, `pong`, `sync`, `presence.snapshot`, `presence.changed`,
  `presence.availability`, `notification.new`, `notification.read`, `force_logout`.
  Later phases add inbox events (new message, typing, assignment, status ticks) on the same socket.
- Front end: `static/js/realtime.js` (connection), `notifications.js` (bell, toast, sound,
  desktop pop-up), `presence.js` (online dots). Other scripts use `crmRealtime.on("event", fn)`.

### Pages and languages

- Tabler (Bootstrap 5) + HTMX + Alpine.js, all vendored in `static/vendor` (no CDN).
- English and Bangla. Each user picks a language and timezone; empty means the company's.
  Data is stored in UTC and shown in the user's timezone (default Asia/Dhaka).
- Error pages: 403, 404, 500 and the CSRF failure page, in both languages.
- Appearance: mode, accent color, sidebar style and corners. Order: the user's own choice, then the
  company default (`CompanySettings.appearance`), then `THEME_DEFAULTS`. All color comes from
  `--tblr-primary`, so one value recolors everything. Saved choices push `ui.theme` to the user's
  other tabs; a new company default pushes `ui.company_theme` to the whole company.
  Code: `apps/core/theme.py`, `static/js/theme.js`, `templates/partials/appearance.html`.

### Encryption

`core.crypto.EncryptedTextField` / `EncryptedJSONField` encrypt channel tokens and passwords with
`FIELD_ENCRYPTION_KEY` (Fernet). Several comma-separated keys allow rotation: the first encrypts,
all decrypt.

## Commands

| Command | What it does |
|---|---|
| `create_root_user --email --name [--password] [--role] [--django-admin]` | First root user (asks for the password if not given) |
| `seed_demo [--force]` | Demo plans, root user, demo company and 4 users (`DEMO_PASSWORD`); refuses when `DEBUG=False` unless `--force` |
| `sync_permissions` | Copy permission codes from code to the database (also runs after `migrate`) |
| `reset_2fa <email>` | Remove a user's authenticator devices (lost phone) |

## Files

```
config/            settings (base, dev, test, prod), urls, asgi (HTTP + WebSocket), celery, routing
apps/core/         TenantModel, middleware, access decorators, TenantModelForm, audit, crypto,
                   realtime push helpers, presence, menus, emails, health check
apps/companies/    Plan, Company, CompanySettings, Subscription, create_company, seed_demo
apps/accounts/     User, Invitation, LoginLog, login / 2FA / invite / reset / profile views,
                   AccountGuardMiddleware, create_root_user, reset_2fa
apps/rbac/         permission list, Role, Team, require_perm, sync_permissions
apps/notifications/ Notification, AppConsumer (the WebSocket), presence sweep, bell views
apps/root/         root dashboard
templates/         layouts, partials, accounts, dashboards, emails, error pages
static/            css/app.css, js/{app,realtime,notifications,presence,theme}.js, img, vendor
locale/bn/         Bangla translations
scripts/           i18n.py (extract / compile / check), vendor.mjs
tests/             tenancy, isolation, companies, rbac, auth, access, realtime, core, commands,
                   theme
```

## Next: Phase 2

Root panel for companies and plans: create, edit, suspend, restore and close companies,
plans and limits, subscriptions, manual payments, and "log in as" (impersonation, with audit).
