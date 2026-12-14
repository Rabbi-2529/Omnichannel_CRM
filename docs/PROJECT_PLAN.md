# Omnichannel CRM (Python / Django): Project Plan

- **Date:** 2026-12-13
- **Status:** Phase 1 (foundation) is built; see [PHASE_1.md](PHASE_1.md). Decisions are in section 19.
- **Project folder:** `C:\xampp\htdocs\omnichannel_crm` · GitHub `Rabbi-2529/Omnichannel_CRM`
- **Stack:** Python 3.12, Django 5.2 LTS, PostgreSQL, Redis, Celery, Django Channels
- **Account levels:** **Root → Company → User.** Root creates companies. Each company's admin creates that company's users.

---

## 1. What we are building

One web application where a business (a **Company**) talks to its customers on every channel from **one inbox**, and keeps all customer data (contacts, deals, tickets, tasks) in one place.

| Channel | Example |
|---|---|
| Website live chat | a chat button on the company's own website |
| SMS | through the existing `sms_server` API |
| Email | the company's support mailbox |
| WhatsApp Business | the company's WhatsApp number |
| Facebook Messenger | the company's Facebook page |
| Instagram DM | the company's Instagram business account |
| Telegram | the company's Telegram bot |
| Voice (later) | click-to-call, call logs, voice broadcast |

Every message from every channel lands in the same **unified inbox**, is linked to the same **contact**, and can be assigned to an agent, turned into a ticket or a deal, and reported on.

The platform is **multi-company (SaaS)**: one installation serves many companies, and no company can ever see another company's data.

### Words used in this plan

| Word | Meaning |
|---|---|
| **Root** | The platform owner (us). Super admin of the whole system. |
| **Company** | A business that uses the CRM (a tenant). Created by root. |
| **User** | A login that belongs to one company (owner, admin, manager, agent). |
| **Contact** | A customer person the company talks to. Contacts never log in. |
| **Account** | A customer's organisation (for B2B). Named "Account" so it is never mixed up with "Company". |
| **Channel account** | One connected channel of a company: one WhatsApp number, one Facebook page, one mailbox, one widget. |
| **Conversation** | One thread with a contact on one channel account. Has messages, a status and an assignee. |

---

## 2. Account levels: Root → Company → User

```
Root (platform owner)
 ├── Root staff (optional, with root roles)
 ├── Plans / packages
 └── Company A  ← created by Root
      ├── Owner (company admin)  ← created by Root together with the company
      ├── Admin / Manager / Agent / custom roles  ← created by the Owner or an Admin
      ├── Teams (Sales, Support, ...)
      ├── Channel accounts (WhatsApp number, FB page, mailbox, widget, SMS)
      └── CRM data (contacts, conversations, deals, tickets, campaigns, ...)
 └── Company B  (fully separate from Company A)
      └── ...
```

| Level | Who | Created by | Panel | Can do |
|---|---|---|---|---|
| **Root** | Platform owner | `manage.py create_root_user` (first one); then other root staff from the root panel | `/root/` | Plans, create/edit/suspend companies, create each company's owner, subscriptions and payments, global settings, "login as company", platform reports, audit log |
| **Root staff** | Our support/sales staff | Root | `/root/` | Only what their root role allows (e.g. view companies, support only) |
| **Company Owner** | The company's main admin | Root (when the company is created) | `/app/` | Everything inside the company, including billing and transferring ownership |
| **Company users** | Admin, Manager, Agent, custom roles | Owner or Admin | `/app/` | Only what their role allows (section 12) |
| **Contacts** | The company's customers | Created automatically from incoming messages, or by users / import / API | none | Chat on channels only |

Rules:

1. A company user belongs to **exactly one company**. A root user belongs to **no company**.
2. A user can only create users **in their own company** and only with a role that is **not higher than their own** (an Admin cannot create an Owner).
3. Every company has **at least one Owner**. Ownership can be transferred, never removed.
4. The number of active users is limited by the company's **plan** (root can override per company).
5. Users are **deactivated, not deleted**, so conversation history keeps the name of who replied.

---

## 3. Main flows

### 3.1 Root creates a company

Root panel → **Companies → Create company**

| Section | Field | Note |
|---|---|---|
| Company | Company name * | |
| | Short name (slug) * | auto from the name, unique, used in the widget and URLs |
| | Business type, address, country | country default Bangladesh |
| | Company email *, phone * | |
| | Logo | |
| | Timezone | default `Asia/Dhaka` |
| | Language | English / Bangla |
| Plan | Plan * | sets limits: users, channels, contacts, monthly messages, storage, features |
| | Trial days **or** start / end date | |
| | Status | Trial / Active |
| | Limit overrides (optional) | e.g. 5 extra users for this company |
| | Root notes | seen by root only |
| Owner | Full name *, email * (login), mobile * | |
| | Password **or** "send invite link" | invite link is the default |
| | Send welcome email / SMS | |

On **Save**, one service function `companies.services.create_company()` does everything in **one database transaction** (all or nothing):

1. Checks: slug and owner email are unique, plan is active.
2. Creates the `Company` and its `CompanySettings` with defaults (business hours Sunday–Thursday 10:00–18:00, auto-assign off, away message).
3. Creates the `Subscription` (trial or paid dates).
4. Creates the system roles **Owner, Admin, Manager, Agent** with their default permissions.
5. Creates defaults: team "Support", pipeline "Sales" with stages (New, Qualified, Proposal, Negotiation, Won, Lost), ticket categories, one SLA policy.
6. Creates the **Owner user** (`company = this company`, role Owner, `must_change_password = True` if root typed a password).
7. Writes an audit log line `company.created`.

After the transaction commits, a Celery task sends the welcome email (and SMS) with the login or invite link.

Root can later, from the company page:

- edit details, change plan, extend the subscription, override limits
- **suspend** (users cannot log in, incoming messages are still stored, nothing is sent) and **activate**
- reset the owner's password, resend the invite
- **login as company** (see 3.4)
- see usage: users, channels, contacts, messages this month, storage
- **close** the company (soft delete; data kept 30 days, export offered, then removed by a scheduled job)

### 3.2 Company admin creates a user

Company panel → **Settings → Users → Add user** (needs permission `settings.users`)

| Field | Note |
|---|---|
| Full name *, email * (login), mobile | email is unique in the whole system |
| Role * | Admin, Manager, Agent or a custom role, never higher than the creator's own |
| Teams | one or more |
| Channel access | all channels, or chosen channel accounts only |
| Max open chats | used by auto-assign, default 10 |
| Password **or** invite link | invite is the default; invite links expire in 72 hours |

Checks: seat limit of the plan, unique email, no role escalation.
**Deactivate user:** login blocked at once (sessions ended); their open conversations go back to the unassigned queue or to a chosen user; history stays.

### 3.3 Login: where each level goes

| Situation | Result |
|---|---|
| Root user | `/root/` dashboard |
| Company user, company Active or Trial | `/app/` (agents land on the inbox, others on the dashboard) |
| Company suspended | Login refused: "Your company account is suspended. Please contact support." |
| Subscription expired, after the grace days | Owner (and users with `settings.billing`) see the billing page only; other users are refused |
| User deactivated | Login refused |
| Invite not accepted | Must use the invite link to set a password first |
| `must_change_password` | Must set a new password before anything else |
| 2FA on | Second step: authenticator code (or email/SMS code) |
| 5 wrong passwords | Locked for 15 minutes (and logged) |

Two-factor login is **required for root users** and optional for companies (a company owner can make it required for the whole company).

### 3.4 Root "login as company"

- Root picks a company user and clicks **Login as**. Needs root permission `root.companies.login_as`.
- A red bar on every page: "You are logged in as X (Company Y). Return to root."
- While impersonating, root cannot change that user's password, email or 2FA.
- Start and end are written to the audit log with the root user's name.

---

## 4. Rules for the whole project

1. **Every company-owned table has a `company_id`.** No query on such a table without a company filter. Enforced in four layers (section 8) and by tests.
2. **Public IDs are UUIDs.** URLs never show the numeric primary key (`/app/contacts/6f1c.../`), so nobody can guess other records.
3. **Custom user model from day one** (`accounts.User`, login by email).
4. **Business logic lives in `services.py`**, not in views, forms or templates. Views are thin. The same service is used by the web page, the API and Celery tasks.
5. **Nothing slow runs inside a web request.** Sending messages, campaigns, imports, exports, email polling and webhook processing all run in **Celery**.
6. **Webhooks:** check the signature → save the raw event → answer `200` within 1 second → process in Celery. Every event is **idempotent** (the same provider message ID is never saved twice).
7. **Times are stored in UTC** (`USE_TZ = True`) and shown in each company's timezone (default `Asia/Dhaka`). This is different from the sms_server conversion, which keeps naive local times for the old database.
8. **Secrets are encrypted** in the database (channel tokens, SMTP passwords, API keys of providers). The encryption key lives only in `.env`.
9. **Django migrations are used** for this new database (unlike sms_server, where the database is shared with Laravel). Every migration is reviewed; the SQL is printed with `sqlmigrate` before it runs on production.
10. **Git from the first day**, with code review, CI (lint + tests) and three environments: dev, staging, production.
11. **English and Bangla** in the UI from the start (Django i18n), so no text is hard-coded.

---

## 5. Modules

Tags: **MVP** = first release, **v1** = full first version, **Later** = after v1.

| Module | What it does | When |
|---|---|---|
| Root panel | Dashboard, plans, companies, root staff, global settings, audit log, system health | MVP |
| Company admin | Company profile, business hours, holidays, users, roles, teams | MVP |
| Accounts / auth | Login, logout, forgot password, invite, 2FA, profile, availability (online / away) | MVP |
| Contacts | Contacts, identities per channel, accounts (customer orgs), tags, custom fields, segments, import / export, merge duplicates, timeline | MVP |
| Unified inbox | Conversations from all channels, filters (mine / unassigned / team / all), assign, transfer, snooze, resolve, internal notes with @mention, canned replies, attachments, real-time updates, typing, read ticks | MVP |
| Channels: webchat, SMS, email | First three channels | MVP |
| Channels: WhatsApp, Messenger, Instagram, Telegram | Meta and Telegram channels, WhatsApp templates, 24-hour window | v1 |
| Activities | Tasks, reminders, notes, call logs, timeline on every record | MVP |
| Sales pipeline | Pipelines, stages, deals (kanban + list), won/lost, products (optional) | v1 |
| Helpdesk tickets | Tickets with numbers, categories, priorities, SLA with business hours, CSAT survey | v1 |
| Campaigns | Broadcast by SMS, WhatsApp template or email to a segment; schedule; opt-out; delivery report | v1 |
| Automation | Rules (trigger → conditions → actions), auto-assign, away / welcome replies, keyword routing, idle auto-resolve, simple menu bot | v1 |
| Reports | Dashboards, agent performance, channel volume, response and resolution times, SLA, funnel, campaigns, CSAT; Excel / PDF export | v1 (basic dashboard in MVP) |
| Notifications | In-app bell, sound, desktop pop-up, email; real time over WebSocket | MVP |
| Billing | Plan limits, usage, invoices, bKash and SSLCommerz payments, expiry reminders, auto-suspend | v1 |
| Public API + webhooks | REST API with company API keys, outgoing webhooks with signatures and retries, OpenAPI docs | v1 |
| Voice / call centre | Click-to-call through a SIP / IP-PBX, WebRTC softphone, call recordings, IVR | Later |
| Chatbot builder | Visual flow builder | Later |
| AI assist | Reply suggestions, conversation summary, sentiment, auto-tagging | Later |
| Agent mobile app | Android / iOS app on the public API with push notifications | Later |
| Knowledge base / customer portal | Help articles, customers see their tickets | Later |
| Reseller level | Root → Reseller → Company (like sms_server) | Later, only if needed |

---

## 6. Channels

### 6.1 Channel list

| Channel | Provider / API | Incoming | Outgoing | Special rules | When |
|---|---|---|---|---|---|
| Website chat | Our own widget (JavaScript + WebSocket) | WebSocket | WebSocket | Pre-chat form, offline form, allowed domains only | MVP |
| SMS | `sms_server` HTTP API (`/api/v1/send`, `/api/v1/balance`, `/api/v1/sms-campaign-report`) with the company's own API key | **Not available today** (see risk 3) | API call | Masking / non-masking sender ID, Bangla Unicode part count and cost shown before sending | MVP (outgoing + delivery status) |
| Email | Company's IMAP + SMTP (Gmail / Outlook OAuth later) | IMAP polling every minute | SMTP | Threading by `Message-ID` / `In-Reply-To`; incoming HTML is sanitised | MVP |
| WhatsApp | WhatsApp Business Cloud API (Meta) | Meta webhook | Graph API | Free text only within **24 hours** of the customer's last message; after that only **approved templates**; Meta charges the company's WhatsApp account | v1 |
| Messenger | Meta Graph API (page) | Meta webhook | Send API | 24-hour window; "human agent" tag needs Meta approval | v1 |
| Instagram DM | Meta Instagram messaging API (Instagram professional account) | Meta webhook | Send API | 24-hour window | v1 |
| Telegram | Telegram Bot API | Webhook with secret token | Bot API | Free, no approval needed | v1 |
| Voice | IP-PBX / SIP provider; `sms_server` Voice API (`/api/v1/voice-send`, `/api/v1/voice-report`) for voice broadcast | PBX events | Click-to-call / API | Recordings are private files | Later |

### 6.2 One adapter per channel

Every channel is a class with the same methods, so the inbox, campaigns and automation never care which channel it is. A new channel means one new adapter file.

```python
class ChannelAdapter:
    type = "whatsapp"  # sms, email, webchat, messenger, ...

    def verify_webhook(self, request) -> bool: ...  # signature / token check
    def parse_events(self, payload) -> list[InboundEvent]: ...  # messages + status updates
    def send(self, message) -> SendResult: ...  # returns the provider message ID
    def download_media(self, media_ref) -> File: ...
    def can_send_free_text(self, conversation) -> bool: ...  # 24-hour window rules
    def test_connection(self, channel_account) -> bool: ...
```

### 6.3 Incoming message flow

```
Provider (WhatsApp / Messenger / Telegram / SMS / Email poller / Widget)
   │  HTTPS webhook
   ▼
/webhooks/<provider>/...  → check signature → save WebhookEvent (raw JSON) → 200 OK (under 1 s)
   │  Celery queue "inbound"
   ▼
Adapter.parse_events()  → for each message:
   ├─ find or create ContactIdentity (phone / email / page user ID / chat ID) → Contact
   ├─ find the open Conversation for this contact + channel account, or create one
   ├─ save Message (skip if the provider message ID already exists)
   ├─ download media to storage
   ├─ run automation rules → auto-assign → start SLA timers
   └─ push to agents over WebSocket + notifications (bell, sound, desktop)
```

### 6.4 Outgoing message flow

```
Agent presses Send → Message saved (status "queued") → shown at once with a clock icon
   │  Celery queue "outbound" (3 retries, growing delay)
   ▼
Adapter.send() → provider → provider message ID saved, status "sent" (one tick)
   ▼
Provider status webhooks (or SMS report polling) → "delivered" (two ticks) → "read" (blue) / "failed" (red, with the reason)
   ▼
Each status change is pushed to the open inbox over WebSocket
```

### 6.5 Conversation rules

- One **open** conversation per contact per channel account.
- A new message on a **resolved** conversation reopens it if it comes within N hours (company setting, default 24 h); otherwise a new conversation starts.
- Auto-assign modes (company or team setting): manual, round-robin, least busy (below the agent's "max open chats"), online agents only, and **sticky** (same agent as last time if they are online).
- Unassigned conversations waiting longer than X minutes alert the managers.
- Contacts are merged automatically when the phone number (E.164 format) or email matches; other duplicates can be merged by hand.

---

## 7. Technology stack

| Need | Choice | Why |
|---|---|---|
| Language / framework | Python 3.12, **Django 5.2 LTS** | Security fixes until April 2028; move to the next LTS (6.2, due 2027) in year two |
| Database | **PostgreSQL 16 or 17** (recommended) | JSON fields, full-text search for messages, good concurrency. MariaDB 10.11 also works (decision 2) |
| Cache, queue broker, WebSocket layer | **Redis 7** | One service for three jobs |
| Background jobs | **Celery 5** + `django-celery-beat` | Sending, campaigns, imports, polling, scheduled jobs |
| Real time | **Django Channels 4** + `channels-redis` | Inbox updates, typing, presence, website chat |
| App server | Uvicorn workers under Gunicorn (ASGI) behind **Nginx** | One server process type for HTTP and WebSocket |
| Pages | Django templates + **Bootstrap 5** (Tabler admin theme) + **HTMX** + **Alpine.js** | Fast to build, no separate frontend project; the inbox page uses a small JavaScript module over WebSocket |
| Website widget | Plain JavaScript, bundled with esbuild | Small file, no conflicts with the customer's website |
| API | Django REST Framework + `drf-spectacular` (OpenAPI docs) + `django-filter` | Public API and the future mobile app |
| Passwords / login security | Argon2 (`argon2-cffi`), `django-otp` (2FA), `django-axes` (lockout) | |
| Settings | `django-environ` (`.env`) | |
| Files | Local `media/` first; `django-storages` for S3-compatible storage later | Attachments are private and served only after a permission check |
| Phone numbers | `phonenumbers` (default region BD) | E.164 everywhere |
| HTML sanitising | `nh3` | Incoming emails and any user HTML |
| Encryption | `cryptography` (Fernet) | Channel tokens and passwords |
| Outgoing HTTP | `httpx` with timeouts + `tenacity` retries | |
| Email in | `imap-tools` | |
| Excel / PDF | `openpyxl`; WeasyPrint for invoices and reports | |
| Errors and monitoring | Sentry, Flower (Celery), uptime checks | |
| Tests | `pytest`, `pytest-django`, `factory_boy`, Playwright (browser tests), Locust (load) | |
| Code quality | `ruff` (lint + format), `pre-commit`, `pip-audit` | |

Development on Windows: Celery and Redis do not run well on Windows. Use **Docker Desktop or WSL2** for PostgreSQL, Redis and Celery (or `celery -P solo` for quick local tests).

---

## 8. Keeping companies apart (multi-tenancy)

**Choice: one database, shared tables, a `company_id` column on every company-owned table.** It is the simplest to build, back up and report on, and works on PostgreSQL and MariaDB. Schema-per-company (`django-tenants`) is not needed at this size.

Four layers stop one company from seeing another's data:

| Layer | How |
|---|---|
| 1. Model | Every company-owned model extends `TenantModel` (`company` foreign key, not null, indexed). Its manager has `.for_company(company)`. |
| 2. Request | `CurrentCompanyMiddleware` sets `request.company` from the logged-in user (or the impersonated user). Root pages have no company. |
| 3. Views and forms | `CompanyRequiredMixin` for views; every lookup is `get_object_or_404(Model.objects.for_company(request.company), public_id=...)`. `TenantModelForm` limits **every** dropdown (users, teams, tags, pipelines) to the same company. Dropdowns are the most common leak. |
| 4. Background and real time | Celery tasks always receive `company_id`. WebSocket groups are named per company and per user (`co_<id>_inbox`, `user_<id>`). |

Plus a **cross-company test suite**: for every URL that takes an ID, a user from company B must get **404**. It runs in CI on every change.

```python
class TenantModel(TimeStampedModel):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, db_index=True)

    objects = TenantManager()  # .for_company(company)

    class Meta:
        abstract = True
```

---

## 9. Folder structure

```
omnichannel_crm/
├── manage.py
├── pyproject.toml                 # ruff, pytest settings
├── requirements/
│   ├── base.txt
│   ├── dev.txt
│   └── prod.txt
├── .env.example
├── docker-compose.yml             # postgres, redis, celery for local dev
├── config/                        # Django project
│   ├── settings/
│   │   ├── base.py
│   │   ├── dev.py
│   │   ├── test.py
│   │   └── prod.py
│   ├── urls.py
│   ├── asgi.py                    # HTTP + WebSocket routing
│   ├── wsgi.py
│   └── celery.py
├── apps/
│   ├── core/            # TimeStampedModel, TenantModel, middleware, mixins, audit log, encryption, utils
│   ├── accounts/        # User, login, 2FA, invites, password reset, profile, login log
│   ├── rbac/            # permission list, roles, teams, decorators
│   ├── companies/       # Company, CompanySettings, business hours, holidays, create_company service
│   ├── root/            # root panel pages: dashboard, companies, plans, staff, global settings, system health
│   ├── billing/         # plans, subscriptions, usage, invoices, payments (bKash, SSLCommerz), limits
│   ├── contacts/        # contacts, identities, accounts, tags, custom fields, segments, import/export, merge
│   ├── channels/        # ChannelAccount, WebhookEvent, templates, adapters/
│   │   └── adapters/    # base.py, webchat.py, sms_server.py, email.py, whatsapp.py, messenger.py, instagram.py, telegram.py
│   ├── inbox/           # conversations, messages, attachments, assignment, routing, canned replies, consumers (WebSocket)
│   ├── webchat/         # widget settings, visitors, widget script, visitor WebSocket consumer
│   ├── activities/      # tasks, reminders, notes, call logs, timeline
│   ├── sales/           # pipelines, stages, deals, products
│   ├── tickets/         # tickets, categories, SLA policies, CSAT
│   ├── campaigns/       # campaigns, recipients, opt-outs
│   ├── automation/      # rules, rule engine, auto replies, menu bot
│   ├── reports/         # daily rollups, dashboards, exports
│   ├── notifications/   # in-app notifications, email, desktop, sound
│   ├── api/             # REST API v1, API keys, outgoing webhooks
│   └── integrations/    # sms_server client, (later) AI assist, PBX
├── templates/
│   ├── layouts/         # auth.html, root.html, app.html
│   ├── partials/        # menus, alerts, pagination, modals
│   ├── accounts/  root/  companies/  contacts/  inbox/  ...   # one folder per app
│   └── emails/          # welcome, invite, password reset, expiry reminder
├── static/              # css, js (inbox.js, widget source), images, vendor (bootstrap, htmx, alpine)
├── locale/              # bn/, en/
├── media/               # uploads (dev only; private)
├── tests/               # per app + cross_company/ + e2e/ + load/
└── docs/                # setup, deploy, user guides (root, company admin, agent), API
```

Each app has the same inside layout: `models.py`, `services.py`, `selectors.py` (read queries), `forms.py`, `views.py`, `urls.py`, `tasks.py` (Celery), `admin.py`, `permissions.py`, `templates/`, `tests/`.

---

## 10. Main tables

All tables marked **(T)** extend `TenantModel`: they have `public_id`, `company_id`, `created_at`, `updated_at`.

### Platform and companies

| Table | Main columns |
|---|---|
| `Plan` | name, code, monthly price, yearly price, max_users, max_channels, max_contacts, monthly_messages, storage_mb, features (JSON flags: campaigns, automation, api, whatsapp, ...), active, sort |
| `Company` | public_id, name, slug (unique), business_type, email, phone, address, country, timezone, language, logo, status (trial / active / suspended / expired / closed), plan, limit_overrides (JSON), root_notes, created_by, suspended_reason, closed_at |
| `CompanySettings` | company (1:1), business_hours (JSON), holidays, auto_assign_mode, reopen_hours, away_message, welcome_message, require_2fa, ticket_prefix, default_country_code |
| `Subscription` | company, plan, status, trial_ends_at, starts_at, ends_at, grace_days, price, auto_renew |
| `GlobalSetting` | key, value (JSON, secrets encrypted): SMTP, default SMS API, payment gateways, branding |
| `AuditLog` | company (null for root actions), actor, impersonator, action, object type, object id, changes (JSON), IP, time |

### Users and permissions

| Table | Main columns |
|---|---|
| `User` | public_id, email (unique, login), full_name, mobile, avatar, **level** (root / company), **company** (null for root), role, is_owner, status (invited / active / inactive), must_change_password, language, timezone, max_open_chats, availability (online / away / offline), last_seen_at, created_by. A database check makes sure company users have a company and root users do not. |
| `Permission` | code (e.g. `contacts.export`), group, label, level (root / company). Filled from the code by `manage.py sync_permissions`. |
| `Role` | company (null = root role), name, is_system, permissions (many-to-many) |
| `Team` (T) | name, lead, members (many-to-many users), channel accounts, auto_assign |
| `Invitation` (T) | email, role, token hash, expires_at, accepted_at, invited_by |
| `LoginLog` | user, IP, user agent, success, time |

### CRM data

| Table | Main columns |
|---|---|
| `Contact` (T) | full_name, mobile (E.164), email, avatar, account, owner (user), lifecycle_stage (lead / prospect / customer / ...), source, language, tags, custom_fields (JSON), opted_out channels, last_contacted_at, deleted_at |
| `ContactIdentity` (T) | contact, channel_type, channel_account (for page-scoped IDs), external_id (phone / email / PSID / IG ID / Telegram chat ID / visitor ID), display_name. Unique per company + channel account + external_id |
| `Account` (T) | name, industry, website, phone, address, owner |
| `Tag` (T), `CustomField` (T), `Segment` (T) | segment = saved filter (JSON) |
| `ContactImport` (T) | file, column mapping, status, totals, error file |
| `Task` (T) | title, due_at, remind_at, assigned_to, related object, status, priority |
| `Activity` (T) | type (note / call / meeting / email / system), related object, user, body, time. Drives every timeline. |
| `Pipeline` (T), `Stage` (T) | stage order, probability, is_won, is_lost |
| `Deal` (T) | title, contact, account, pipeline, stage, value, currency (BDT), expected_close, owner, status, lost_reason |
| `Ticket` (T) | number (per company, e.g. `TCK-000123`), subject, contact, conversation, category, priority, status, assigned_to, team, sla_policy, first_response_due, resolve_due, resolved_at, csat |
| `SlaPolicy` (T) | per priority: first response minutes, resolve minutes, business hours only |

### Channels and inbox

| Table | Main columns |
|---|---|
| `ChannelAccount` (T) | type, name, status (connected / error / disabled), external_id (page ID, phone number ID, bot ID, mailbox), credentials (encrypted JSON), settings (JSON), default team |
| `WebhookEvent` | channel_account, provider, event_id (unique per provider), headers, payload (JSON), status, error, received_at, processed_at. Raw events kept 30 days. |
| `MessageTemplate` (T) | channel_account, name, language, category, body, components (JSON), provider status (approved / pending / rejected) |
| `Conversation` (T) | contact, identity, channel_account, status (open / pending / snoozed / resolved), priority, assigned_to, team, subject, last_message_at, last_inbound_at (24-hour window), first_response_at, resolved_at, snoozed_until, unread_count, tags |
| `Message` (T) | conversation, direction (in / out), sender (contact / user / bot / system), type (text / image / audio / video / file / location / template / note), body, payload (JSON), provider_message_id (unique per channel account), status (queued / sent / delivered / read / failed), error, sent_at, delivered_at, read_at |
| `Attachment` (T) | message, file, mime type, size, original name |
| `ConversationEvent` (T) | conversation, type (assigned / transferred / status changed / tagged), by user, data |
| `CannedResponse` (T) | shortcut (`/price`), title, body, shared or personal, team |
| `WebWidget` (T) | channel_account, widget key, allowed domains, colours, greeting, pre-chat fields, offline message |
| `Visitor` (T) | widget, visitor token, contact, IP, country, browser, current page, last_seen_at |

### Campaigns, automation, billing, API, reports

| Table | Main columns |
|---|---|
| `Campaign` (T) | name, channel_account, template, segment, scheduled_at, status, totals (recipients, sent, delivered, failed, replied), created_by |
| `CampaignRecipient` (T) | campaign, contact, identity, status, message, error |
| `OptOut` (T) | contact or identity, channel type, reason (STOP keyword / unsubscribe link / manual), time |
| `AutomationRule` (T) | name, trigger (message received, conversation created, conversation idle, ticket created, deal stage changed, contact created), conditions (JSON), actions (JSON), active, order, stop_after |
| `AutomationLog` (T) | rule, object, result, time |
| `Invoice` | company, number, period, amount, status, due_date, PDF |
| `Payment` | invoice, gateway (bkash / sslcommerz / manual), transaction ID, amount, status, raw response |
| `UsageCounter` | company, month, metric (messages_out, contacts, storage_mb), value |
| `ApiKey` (T) | name, prefix, key hash, scopes, last_used_at, revoked_at |
| `WebhookEndpoint` (T), `WebhookDelivery` (T) | URL, events, secret, active; delivery attempts, response code, next retry |
| `Notification` (T) | user, type, title, body, link, read_at |
| `DailyStat` (T) | date, channel, team, user, new conversations, resolved, messages in / out, average first response, average resolve time, CSAT |

---

## 11. URL map

| Area | URLs |
|---|---|
| Public | `/login/`, `/logout/`, `/password/forgot/`, `/password/reset/<token>/`, `/invite/<token>/`, `/2fa/` |
| Root panel | `/root/` dashboard · `/root/companies/` (list, `create/`, `<id>/`, `<id>/edit/`, `<id>/suspend/`, `<id>/activate/`, `<id>/login-as/<user>/`) · `/root/plans/` · `/root/staff/` · `/root/roles/` · `/root/billing/` · `/root/settings/` · `/root/audit-log/` · `/root/system/` (queues, webhook errors) |
| Company panel | `/app/` dashboard · `/app/inbox/` and `/app/inbox/<conversation>/` · `/app/contacts/` · `/app/accounts/` · `/app/deals/` · `/app/tickets/` · `/app/tasks/` · `/app/campaigns/` · `/app/automation/` · `/app/reports/` · `/app/settings/` (company, users, roles, teams, channels, widget, canned replies, tags, custom fields, business hours, API keys, webhooks, billing) · `/app/profile/` |
| Public API | `/api/v1/contacts/`, `/api/v1/conversations/`, `/api/v1/messages/`, `/api/v1/deals/`, `/api/v1/tickets/` · docs at `/api/docs/` |
| Incoming webhooks | `/webhooks/meta/` (WhatsApp, Messenger, Instagram; routed by page / phone number ID) · `/webhooks/telegram/<channel>/` · `/webhooks/sms/<channel>/` · `/webhooks/email/<channel>/` (if an inbound mail service is used) · `/webhooks/payments/bkash/`, `/webhooks/payments/sslcommerz/` |
| Widget | `/widget/<widget key>.js` · `/widget/api/...` |
| WebSocket | `/ws/app/` (agents) · `/ws/widget/<widget key>/` (website visitors) |

---

## 12. Permissions

Permissions are codes in `apps/rbac/permissions.py`. Menus, buttons, views and API endpoints all check the same codes (`@require_perm("contacts.export")`).

### Root permissions

`root.dashboard` · `root.companies.view` · `root.companies.create` · `root.companies.edit` · `root.companies.suspend` · `root.companies.close` · `root.companies.login_as` · `root.plans.manage` · `root.billing.manage` · `root.staff.manage` · `root.settings.manage` · `root.audit.view` · `root.system.view`

### Company permissions and default roles

| Permission | Owner | Admin | Manager | Agent |
|---|:-:|:-:|:-:|:-:|
| `dashboard.view` | ✓ | ✓ | ✓ | ✓ |
| `inbox.view_assigned` (own + unassigned in own teams) | ✓ | ✓ | ✓ | ✓ |
| `inbox.view_team` | ✓ | ✓ | ✓ | |
| `inbox.view_all` | ✓ | ✓ | ✓ | |
| `inbox.reply` | ✓ | ✓ | ✓ | ✓ |
| `inbox.assign` (assign to others / transfer) | ✓ | ✓ | ✓ | |
| `contacts.view` / `create` / `edit` | ✓ | ✓ | ✓ | ✓ |
| `contacts.delete` / `merge` | ✓ | ✓ | ✓ | |
| `contacts.import` / `export` | ✓ | ✓ | ✓ | |
| `deals.view_own` / `tickets.view_own` / `tasks.manage` | ✓ | ✓ | ✓ | ✓ |
| `deals.view_all` / `tickets.view_all` | ✓ | ✓ | ✓ | |
| `campaigns.create` / `send` | ✓ | ✓ | ✓ | |
| `automation.manage` | ✓ | ✓ | | |
| `reports.view_own` | ✓ | ✓ | ✓ | ✓ |
| `reports.view_all` / `export` | ✓ | ✓ | ✓ | |
| `settings.users` / `roles` / `teams` | ✓ | ✓ | | |
| `settings.channels` / `company` / `api` | ✓ | ✓ | | |
| `settings.canned` / `tags` / `fields` | ✓ | ✓ | ✓ | |
| `settings.billing` | ✓ | | | |
| Transfer ownership | ✓ | | | |

Companies can copy a role and change its permissions (custom roles). System roles cannot be deleted.

---

## 13. Phases

```
0 → 1 → 2 → 3 → 4 → 5 ─┬─ 6  WhatsApp, Messenger, Instagram, Telegram
                        ├─ 7  Sales pipeline + helpdesk
                        ├─ 8  Campaigns + automation
                        ├─ 9  Reports
                        └─ 11 Public API + webhooks
        2 ──────────────── 10 Billing (can start once the root panel exists)
                                   ↓
                        12 Hardening, pilot, launch
```

Estimates assume **3 developers** (2 full-stack Django, 1 UI / front end) plus a part-time tester. Change the team, and the weeks change.

| Phase | What | Weeks |
|---|---|---|
| 0 | Kick-off, decisions, accounts with providers | 1 |
| 1 | Foundation: project, users, companies base, roles, login, layouts | 2 |
| 2 | Root panel: plans, create company + owner, company management | 2 |
| 3 | Company admin: users, roles, teams, settings | 2 |
| 4 | Contacts, accounts, tasks, timeline, import / export | 2–3 |
| 5 | Unified inbox + website chat + SMS + email | 4 |
| **MVP release** | phases 0–5 | **about 12 weeks (3 months)** |
| 6 | WhatsApp, Messenger, Instagram, Telegram | 3 |
| 7 | Sales pipeline + helpdesk tickets + SLA + CSAT | 3 |
| 8 | Campaigns + automation | 3 |
| 9 | Reports and dashboards | 2 |
| 10 | Billing and subscriptions | 2 |
| 11 | Public API + outgoing webhooks | 1–2 |
| 12 | Hardening, pilot with 2–3 companies, launch | 2 |
| **v1 release** | all phases, with phases 6–11 partly side by side | **about 6–7 months** |

### Phase 0: Kick-off and decisions (1 week)

- Settle the open decisions in section 19.
- Create the git repository, CI pipeline (ruff + pytest), staging server, domain and SSL.
- **Start Meta Business verification and create the Meta app now.** WhatsApp, Messenger and Instagram need business verification and app review, which can take weeks.
- Create a Telegram test bot and a test `sms_server` user with an API key.
- Pick the admin theme; draw wireframes for: root company list / create company, company users page, inbox, contact page.
- **Done when:** decisions are written down, an empty project passes CI, staging is reachable.

### Phase 1: Foundation (2 weeks)

- Project skeleton (`config/settings` split, `.env`), PostgreSQL, Redis, Celery and Channels connected; `docker-compose.yml` for local development.
- `core`: `TimeStampedModel`, `TenantModel`, `CurrentCompanyMiddleware`, `CompanyRequiredMixin`, `TenantModelForm`, audit log, encryption helper.
- `accounts`: custom `User`, login, logout, forgot / reset password, invite accept, forced password change, 2FA, login log, lockout.
- `rbac`: permission list, `sync_permissions` command, `Role`, `@require_perm`, menus built from permissions.
- `companies`: `Company`, `CompanySettings`, `Plan`, `Subscription` models.
- Layouts: auth, root, app; English + Bangla files; 403 / 404 / 500 pages.
- `manage.py create_root_user`.
- **Done when:** a root user logs in to `/root/`, a seeded company user logs in to `/app/`, the cross-company test suite exists and runs in CI.

### Phase 2: Root panel (2 weeks)

- Root dashboard: companies by status, trials ending, subscriptions expiring in 7 days, messages today.
- Plans: create / edit / disable.
- Companies: list (search, filter by status / plan), **create company + owner** (section 3.1), company page (usage, users, channels, subscription, audit), edit, change plan, extend, suspend / activate, reset owner password, resend invite, **login as**, close / restore.
- Root staff and root roles; global settings (SMTP, default SMS API, payment gateways, branding); audit log page.
- **Done when:** root creates a company → the owner gets the welcome email → the owner sets a password and lands in `/app/`.

### Phase 3: Company admin (2 weeks)

- Company profile, logo, timezone, language, business hours, holidays.
- Users: list, add (section 3.2), invite, edit, deactivate with reassignment, reset password, seat limit.
- Roles: system roles + custom roles with a permission grid. Teams.
- My profile: password, 2FA, avatar, availability, notification choices.
- **Done when:** the owner creates a manager and an agent; the agent sees only allowed menus and pages (tested per role); an extra user beyond the plan limit is refused.

### Phase 4: Contacts and CRM base (2–3 weeks)

- Contact list (search, filters, saved views, bulk tag / assign / delete), contact form, contact page with timeline, identities, accounts, tags, custom fields, segments.
- Import CSV / Excel with column mapping and duplicate rules (runs in Celery, shows progress, gives an error file); export (permission + audit log); merge duplicates.
- Tasks with reminders, notes, activity timeline.
- **Done when:** 50,000 contacts import in the background with no timeout; duplicates by phone / email are found.

### Phase 5: Unified inbox + first channels (4 weeks)

- `ChannelAccount`, `WebhookEvent`, adapter base and registry, webhook endpoints, Celery queues.
- `Conversation`, `Message`, `Attachment`; inbox page in three panes: list (mine / unassigned / team / all, status, channel, search) · conversation · contact panel.
- Real time over WebSocket: new messages, status ticks, typing, who is online, assignment changes, unread counts; sound and desktop alerts.
- Composer: emoji, attachments, canned replies with `/shortcut`, internal notes with @mention; assign, transfer, snooze, resolve, reopen; auto-assign (round-robin, least busy, online only, sticky).
- **Website chat:** widget script, settings page (colours, greeting, pre-chat form, allowed domains, offline form), visitor tracking.
- **SMS:** outgoing through the `sms_server` API with the company's API key, balance check, delivery status by polling `sms-campaign-report`, part count and cost preview.
- **Email:** IMAP polling + SMTP, threading, sanitised HTML, attachments, signatures.
- Basic dashboard: open, unassigned, resolved today, average first response.
- **Done when:** a visitor on a test website chats live with an agent; email and SMS conversations appear in the same inbox; two agents see each other's changes at once.

### Phase 6: WhatsApp, Messenger, Instagram, Telegram (3 weeks)

- WhatsApp Cloud API: connect a number (decision 7), receive text / media / location / button replies, send text / media, **templates** (sync, preview, send with variables), **24-hour window** (composer switches to "template only" outside it), read receipts.
- Messenger and Instagram DM: connect page / account, receive and send, 24-hour window.
- Telegram bot: connect by token, set webhook with a secret.
- **Done when:** each channel works both ways on staging; window rules are enforced and tested.

### Phase 7: Sales pipeline and helpdesk (3 weeks)

- Pipelines and stages settings; deals kanban (drag and drop) and list; deal page; won / lost; products (optional).
- From a conversation: **create deal** or **create ticket** in one click.
- Tickets: numbering, categories, priorities, statuses, SLA policies with business hours and holidays, breach alerts, ticket views.
- CSAT: after resolve, the customer gets a rating link or buttons.
- **Done when:** SLA timers count only business hours and fire breach alerts; stage changes appear in the timeline.

### Phase 8: Campaigns and automation (3 weeks)

- Campaigns: SMS / WhatsApp template / email to a segment, preview, test send, schedule, speed limit, opt-out (STOP keyword, unsubscribe link), per-recipient status, replies land in the inbox, campaign report. Runs on its own Celery queue so live chat is never slowed down.
- Automation: rules builder (trigger → conditions → actions: assign, tag, reply, set priority, create ticket, notify, call webhook), welcome and away replies by business hours, keyword routing, auto-resolve idle conversations, simple menu bot ("press 1 for sales, 2 for support").
- **Done when:** a 10,000-recipient SMS campaign runs in the background, skips opted-out contacts and shows correct totals.

### Phase 9: Reports and dashboards (2 weeks)

- Nightly and hourly rollups into `DailyStat` (Celery beat).
- Company dashboard; reports: conversations, channels, agent performance, response and resolution times, SLA, deal funnel and forecast, campaigns, CSAT; filters by date / channel / team / agent; Excel and PDF export.
- Root platform reports: companies, usage, revenue.
- **Done when:** report numbers match counts from the raw tables in tests.

### Phase 10: Billing and subscriptions (2 weeks)

- Plan limits enforced everywhere (users, channels, contacts, monthly messages, storage, feature flags) with clear "upgrade your plan" messages.
- Usage counters, invoices (PDF), online payment (bKash, SSLCommerz), manual payment entered by root.
- Expiry reminders 7, 3 and 1 days before (email + SMS), grace days, automatic suspend, renew / upgrade / downgrade.
- **Done when:** an expired company sees only the billing page; a successful payment reactivates it automatically.

### Phase 11: Public API and outgoing webhooks (1–2 weeks)

- API keys per company with scopes; endpoints for contacts, conversations, send message, deals, tickets; rate limits; OpenAPI docs page.
- Outgoing webhooks: choose events, HMAC signature, retries with growing delay, delivery log, "send test".
- **Done when:** a sample script sends a WhatsApp / SMS message and creates a contact through the API.

### Phase 12: Hardening, pilot and launch (2 weeks)

- Security checklist (section 15), load test, backup and restore drill, monitoring and alerts.
- User guides for root, company admin and agent; API docs.
- Pilot with 2–3 real companies for 2 weeks, fix list, then launch.
- **Done when:** the pilot companies worked 2 weeks with no blocking bug and the restore drill succeeded.

---

## 14. MVP: what the first release can do

At the end of phase 5 (about 3 months):

- Root creates plans and companies (with the owner), suspends and activates them, logs in as a company.
- Company owner and admins create users with roles and teams.
- Agents chat with website visitors live, answer emails and send SMS from one inbox, with assignment, notes and canned replies.
- Contacts with history, import / export, tasks and reminders.
- Basic dashboard.

Not in the MVP: WhatsApp / Messenger / Instagram / Telegram, deals, tickets, campaigns, automation, online billing, public API.

---

## 15. Security checklist

- Cross-company test suite green; UUIDs in all URLs.
- Argon2 passwords, password rules, lockout after 5 failed logins, 2FA required for root.
- Secure, HttpOnly, SameSite cookies; session timeout; "log out all devices"; sessions ended when a user is deactivated or the company is suspended.
- CSRF on every form; webhooks are CSRF-exempt but signature-checked (Meta `X-Hub-Signature-256`, Telegram secret token, our own HMAC for SMS / email hooks).
- Channel tokens and passwords encrypted; key in `.env`; plan for key rotation.
- Incoming email HTML sanitised with `nh3`; all user text escaped in templates and in the widget.
- Uploads: size and type limits (type checked from content, not the file name); attachments are **private** and served only after a permission check (Nginx `X-Accel-Redirect`).
- Rate limits on login, API, widget messages and webhook endpoints.
- Audit log for login-as, role and permission changes, exports, deletes, settings and billing changes.
- Security headers: HSTS, CSP, `X-Frame-Options`; the widget is allowed only on the company's listed domains.
- `manage.py check --deploy` and `pip-audit` in CI.
- Daily encrypted backups of the database and media, kept 30 days off the server; a restore test every month.
- Company close: export offered, data removed after 30 days.
- Follow Meta, WhatsApp and Telegram platform policies and local data-protection law (opt-outs, consent for campaigns).

---

## 16. Testing

| Kind | What |
|---|---|
| Unit | Services (create company, create user, routing, SLA maths, limits), adapters with saved real provider payloads |
| Integration | Webhook → contact → conversation → message → WebSocket push; send → status updates |
| Permissions | Every page and API endpoint against every default role |
| Cross-company | Every URL with an ID, user of another company → 404 |
| Browser (Playwright) | Root creates company → owner creates agent → visitor chats → agent replies → resolve |
| Load (Locust) | 200 agents online, 50 incoming messages per second, a 10,000-recipient campaign running at the same time |

Target: 80 % coverage on `services.py` and adapters. CI blocks a merge when tests fail.

---

## 17. Servers and running

| Process | Runs | Note |
|---|---|---|
| Nginx | TLS, static files, private media through `X-Accel-Redirect`, proxy to the app | WebSocket upgrade enabled |
| App | Gunicorn with Uvicorn workers (ASGI) | HTTP + WebSocket |
| Celery workers | queues `inbound` (high), `outbound` (high), `default`, `campaigns` (low), `imports` (low) | Separate queues so bulk work never delays live chat |
| Celery beat | email polling, SMS report polling, SLA checks, reminders, rollups, expiry jobs, cleanup | |
| Redis | cache, broker, WebSocket layer, presence | |
| PostgreSQL | main database | daily backup |

- Start with **one Ubuntu 24.04 LTS server, 4 vCPU / 8 GB RAM**, services under `systemd` (or Docker Compose). Move the database and Redis to their own servers when load grows.
- Environments: dev (Windows + Docker / WSL2), staging (same as production, smaller), production.
- Monitoring: Sentry for errors, Flower for Celery, uptime checks on `/health/`, alerts for disk, memory and queue length.

### Link with sms_server

- The CRM is a **separate project with its own database**. It talks to `sms_server` only over its HTTP API:
  - SMS: `/api/v1/send`, `/api/v1/balance`, `/api/v1/sms-campaign-report`
  - Voice (later): `/api/v1/voice-send`, `/api/v1/voice-report`
- Each company enters its own `sms_server` API key in **Settings → Channels → SMS**, so SMS money stays in `sms_server` balances, where it is today.
- The `sms_server` live chat (users ↔ root support) stays as it is and is not part of the CRM.

---

## 18. Risks

| # | Risk | How it is handled |
|---|---|---|
| 1 | Meta business verification or app review is slow | Start in phase 0; the MVP uses website chat, SMS and email, which need no Meta approval |
| 2 | Letting each company connect its own WhatsApp number in one click needs Meta **Tech Provider** status (Embedded Signup) | Apply early; until approved, connect numbers by hand with a token from the company's own Meta app (decision 7) |
| 3 | **Two-way SMS:** `sms_server` has no incoming-SMS API today, and incoming SMS needs a long code / short code from an operator or aggregator | MVP SMS is outgoing only; plan an incoming-SMS webhook in `sms_server` if a number is available (decision 9) |
| 4 | Data leak between companies | Four-layer design (section 8) + cross-company tests in CI + code review checklist |
| 5 | Bulk campaigns slow down live chat | Separate Celery queues and speed limits |
| 6 | WebSocket load as companies grow | Redis channel layer, load test in phase 12, more app workers behind Nginx |
| 7 | WhatsApp conversation charges surprise companies | Meta bills the company's own WhatsApp account; shown clearly on the channel page and in plan terms |
| 8 | Email from company domains lands in spam | Companies use their own SMTP with SPF / DKIM; a setup guide |
| 9 | Spam or abuse through campaigns | Opt-outs, rate limits, monthly message limits, root can suspend at once |
| 10 | Scope keeps growing | MVP first; new ideas go to the "Later" list unless they replace something |
| 11 | Celery and Redis on Windows | Docker Desktop or WSL2 for development |

---

## 19. Decisions

Settled on 2026-12-13: every recommended answer was accepted when Phase 1 started.

| # | Question | Decision |
|---|---|---|
| 1 | Project folder, repository and domain | `C:\xampp\htdocs\omnichannel_crm`, GitHub `Rabbi-2529/Omnichannel_CRM`; domain to be chosen (e.g. `crm.<your domain>`) |
| 2 | Database | **PostgreSQL 16** (Docker for development, port 5433) |
| 3 | Pages | **Django templates + HTMX + Alpine.js + Tabler (Bootstrap 5)** |
| 4 | Keeping companies apart | **Shared tables with `company_id`** |
| 5 | One email in several companies? | **No: one email = one company** |
| 6 | Company URL | **Same domain, `/app/`** |
| 7 | How companies connect WhatsApp | **Meta Tech Provider + Embedded Signup** (apply in phase 0) |
| 8 | Who pays for SMS | **Company's own `sms_server` API key** |
| 9 | Two-way SMS in v1? | **No, outgoing only** until a number and an `sms_server` webhook exist |
| 10 | Online payments in v1 | **bKash + SSLCommerz in phase 10; manual payments by root before that** |
| 11 | Reseller level | **Not now**; the design allows adding it later |
| 12 | Hosting | **New Ubuntu VPS** for the CRM |
| 13 | Team size and target date | Not given yet; the phase weeks assume one full-time developer |
| 14 | Real time | **100% push over WebSocket, no polling in the browser.** One socket per tab (`/ws/app/`), Redis channel layer, events sent after the database commit, heartbeat every 25 s, automatic reconnect with catch-up of missed events (`sync`), live presence in Redis |
