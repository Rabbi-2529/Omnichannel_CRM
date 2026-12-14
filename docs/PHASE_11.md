# Phase 11: Public API and outgoing webhooks

A company's own programs can now read and change its contacts, conversations, deals and tickets
and send SMS, WhatsApp and email messages through a REST API, with keys that each company makes
and limits to what they need. Webhooks tell the company's systems, within a moment, when something
happens in the CRM: signed, tried again when they fail, with a delivery log that updates live.

> **Honest status.** Everything below is covered by tests, and the example script and webhooks
> were run against the dev server. **No real SMS or WhatsApp message was sent.** SMS went to the
> local SMS stand-in on port 8778; WhatsApp sending through the API is tested with a fake Meta
> API only. The live webhook check used a receiver on 127.0.0.1, which is allowed only because
> `AUTOMATION_ALLOW_PRIVATE_WEBHOOKS=True` was set for that check (never in production).

## Done when

| Goal | Status | How it is checked |
|---|---|---|
| A sample script sends an SMS and creates a contact through the API | Done | `examples/api_example.py`, run live (see "Checked live"); `tests/test_api.py::test_send_sms_to_a_number_makes_the_contact_and_sends_once` |
| ... or a WhatsApp message | Done (mocks) | `test_whatsapp_needs_a_template_to_write_first`: free text outside the 24-hour window is refused (422), an approved template is sent; the script does the same with `--whatsapp` |
| API keys per company, with scopes | Done | `test_a_key_does_only_what_its_scopes_allow`, `test_admin_makes_a_key_sees_it_once_and_revokes_it`, `test_a_key_never_sees_another_company` |
| Rate limits | Done | `test_rate_limit_per_key_with_headers`, `test_many_wrong_keys_lock_the_address_for_a_minute` |
| OpenAPI docs page | Done | `/api/docs/`, `/api/schema/` (JSON or `?format=yaml`); `test_docs_page_schema_and_example`; `manage.py spectacular --validate` gives no warnings |
| Webhooks: events, HMAC signature, retries with growing delays, delivery log, send test | Done | `tests/test_webhooks.py` (15 tests) and the live check |

## Who and where

- **Plan:** the API and webhooks are part of plans with the feature "API and webhooks" (Business
  by default; root can add it to any plan in Root → Plans). Without it the settings pages are
  hidden and every API call answers `403 not_in_plan`. Deals and tickets also need the plan's
  Sales and Helpdesk parts.
- **People:** permission `settings.api` ("Manage API keys and webhooks"): Owner and Admin by default.
- **Pages:** Settings → **API keys** (`/app/settings/api/`) and Settings → **Webhooks**
  (`/app/settings/webhooks/`). The reference is at `/api/docs/` (no login needed; it shows no data).

## API keys

- A key looks like `ock_<8 characters>_<secret>`. It is shown **once**, when it is made, with a
  Copy button; only a SHA-256 fingerprint is kept. The list shows the start of the key, what it may
  do, when and from which address it was last used, and its status.
- Sent as `Authorization: Bearer <key>` (or `X-Api-Key: <key>`).
- **Scopes:** `contacts:read`, `contacts:write`, `conversations:read`, `messages:send`,
  `deals:read`, `deals:write`, `tickets:read`, `tickets:write`. Listing channels needs
  `conversations:read` or `messages:send`.
- A key can expire (30 days, 90 days, a year, or never) and can be revoked at once. At most 25
  active keys per company.
- A key works only while its company may log in (active or trial; also in its grace days). A
  suspended or expired company gets `403 company_inactive`.
- Everything a key changes is in the audit log, with the key's name and no user.

## Endpoints (`/api/v1/`)

| Method and path | Scope | What it does |
|---|---|---|
| `GET /api/v1/` | any | The company, the key's name and scopes |
| `GET POST /contacts/`, `GET PATCH DELETE /contacts/{id}/` | contacts | List (search, mobile, email, tag, lifecycle_stage, updated_since), add, change, delete. A mobile or email another contact has answers `409 contact_exists` with that contact's id |
| `GET /channels/` | conversations:read or messages:send | Channels and whether each can write first (`can_start`) |
| `GET /conversations/`, `GET /conversations/{id}/`, `GET /conversations/{id}/messages/` | conversations:read | Conversations (status, channel, contact, updated_since) and their messages, newest first, internal notes left out |
| `POST /messages/`, `GET /messages/{id}/` | messages:send | Send (below), then follow its status |
| `GET /pipelines/` | deals:read | Pipelines and their stages |
| `GET POST /deals/`, `GET PATCH /deals/{id}/` | deals | Deals; changing `stage` moves the deal (won / lost as in the board) |
| `GET POST /tickets/`, `GET PATCH /tickets/{id}/` | tickets | Tickets; `status` and `priority` follow the helpdesk rules (SLA, timeline) |

Lists come in pages of 50 (`?page=2`, `?per_page=` up to 100) with `count`, `next`, `previous`.
Ids are the same UUIDs as in the CRM's own addresses. Times are ISO 8601 with an offset.

### Sending a message

Three ways: `channel` + `to` (a mobile number or email address; a contact is made when nobody has
it), `channel` + `contact`, or `conversation` (a reply). `text`, `subject` (email) or, for
WhatsApp, `template` (`name`, `language`, `variables`).

- The answer is `201` with the message in `queued`; it moves to `sent`, `delivered`, `read` or
  `failed`, seen with `GET /messages/{id}/` or the `message.status_changed` webhook.
- **`Idempotency-Key` header** (up to 40 characters): the same key again answers `200` with the
  first message and sends nothing.
- The same rules as the inbox: the WhatsApp 24-hour window, channels that cannot write first,
  turned-off channels (`422 cannot_send`). API messages count toward the plan's monthly messages
  (`403 plan_limit` when used up). If a send is refused, no empty conversation is left behind.
- In the inbox these messages show **API: <key name>**.

### Errors

Always `{"error": {"code": "...", "message": "...", "fields": {...}}}`:

| Status | Code | When |
|---|---|---|
| 400 | `invalid` | A field is wrong; `fields` names each one |
| 401 | `unauthorized` | No key, a wrong, revoked or expired key |
| 403 | `missing_scope`, `not_in_plan`, `plan_limit`, `company_inactive` | As named |
| 404 | `not_found` | Not there, or another company's |
| 409 | `contact_exists` | `existing` holds the contact's id |
| 422 | `cannot_send` | The message cannot go out on that channel now |
| 429 | `rate_limited` | Wait `Retry-After` seconds |

### Rate limits

`API_RATE_LIMIT` per key (default 120 a minute). Every answer carries `X-RateLimit-Limit` and
`X-RateLimit-Remaining`. After 20 wrong keys in a minute an address gets `429` for that minute.

## Webhooks

- Up to 10 per company. Each has an https address, a description, the events it wants and its
  own signing secret (`whsec_...`, shown with **Show**, changed with **New secret**).
- **Events:** `contact.created`, `contact.updated`, `conversation.created`,
  `conversation.assigned`, `conversation.status_changed`, `message.received`, `message.sent`,
  `message.status_changed`, `deal.created`, `deal.stage_changed`, `deal.won`, `deal.lost`,
  `ticket.created`, `ticket.status_changed`, and `webhook.test` from **Send test**. Contacts
  brought in by an import do not send `contact.created` (that could be thousands at once).
- Sent only after the change is saved: a change that is rolled back sends nothing.
- Body: `{"id": "<event id>", "event": "...", "created_at": "<UTC>", "data": {...}}`. Headers:
  `X-Webhook-Event`, `X-Webhook-Id` (the event id; the same on every try and on **Send again**),
  `X-Webhook-Delivery`, `X-Webhook-Attempt`, `X-Webhook-Signature`.
- **Signature:** `X-Webhook-Signature: t=<unix time>,v1=<hex>` where hex is HMAC-SHA256 with the
  secret over `"<t>." + raw body`. Receivers should refuse a `t` more than 5 minutes off, compare
  in constant time, and skip an `X-Webhook-Id` they already handled. `examples/webhook_receiver.py`
  does exactly that.
- **Retries:** any answer other than 2xx, or no answer within 10 seconds, is tried again after
  1 min, 5 min, 30 min, 2 h, 6 h and 12 h (7 tries in all), then marked failed. A test event is
  tried once and does not count toward turning the webhook off.
- **Turned off by itself** after 20 events in a row that failed every try. The people with
  `settings.api` get a notification, the audit log notes it, and the page says why. Fix the
  endpoint, **Send test**, then **Turn on**.
- **Delivery log:** filters (waiting, will try again, delivered, failed); each line opens what was
  sent, what the endpoint answered and **Send again**. The log and the "last delivered" line update
  live over the WebSocket. Deliveries are kept 30 days.
- **Address guard:** only `https://` addresses on the public internet, no user name or password in
  the address, no redirects followed, and each request goes to the IP address that was checked (a
  DNS answer cannot switch it to an inside address). `AUTOMATION_ALLOW_PRIVATE_WEBHOOKS=True`
  lifts this for local testing only, as for automation webhooks (Phase 8).

## Example scripts (`examples/`, Python 3.9+, no packages)

```
CRM_URL=https://crm.example.com CRM_API_KEY=ock_... python examples/api_example.py +8801712345678
WEBHOOK_SECRET=whsec_... python examples/webhook_receiver.py 8780
```

`api_example.py` checks the key, adds the contact (or finds it on `409`), picks a connected SMS
channel (`--whatsapp` for WhatsApp, with `WHATSAPP_TEMPLATE="name:lang:value1,value2"`), sends
with an Idempotency-Key and follows the status. `webhook_receiver.py --fail 3` answers 500 to the
first three requests, to watch the retries. Both can be downloaded from the docs page.

## Checked live (dev server, 14 Dec 2026)

With the throwaway company "Billing Check Ltd" (moved by root from Growth to Business to get the
API), the local SMS stand-in and a local receiver; nothing left the machine:

1. Settings → Channels → SMS: connected to the stand-in ("Connected. Balance: 250.75 tk").
2. Settings → API keys → **New key** "Online shop", all scopes: the key shown once with Copy; the
   list shows its start, scopes, "Never" used, Active.
3. Settings → Webhooks → **New webhook** (receiver address, **Tick all** = 14 events) → its page
   with the hidden secret. **Send test** → `webhook.test` 200 in the log; the receiver printed it
   with a valid signature.
4. `examples/api_example.py 01711000123` → "Contact added: API example +8801711000123",
   "Channel: SMS (local stub)", "Message queued", "status: sent", "Done". The delivery log filled
   by itself while the page stayed open: `contact.created`, `conversation.created`,
   `message.sent`, `message.status_changed`, all 200 and all verified by the receiver.
5. A reply through `POST /messages/` (201, `X-RateLimit-Remaining: 119`): the log and "Last
   delivered" changed in place, without reloading the page.
6. The inbox shows both messages as "API: Example script", delivered.
7. Receiver stopped → **Send test** → "Failed" in the log; its details say "Could not connect:
   nothing answered at this address, or it refused us."; the failure streak stayed 0.
8. `/api/docs/`: guide, scopes, every endpoint with its fields, answers and a curl example; no
   sideways scrolling on a phone.

Fixed during the check: the "last delivered" line and the turned-off notice now update live; the
delivery details show the JSON laid out; scope names no longer overflow their box; the `201` answer
and the `text` field have descriptions in the reference.

## Settings (`.env`)

```
API_RATE_LIMIT=120/min
```

Requests a key may make (`<number>/sec`, `/min`, `/hour` or `/day`). `SITE_URL` is shown as the
base address in the docs and the OpenAPI file.

## Files

- `apps/api/`: `models.py` (ApiKey, WebhookEndpoint, WebhookDelivery), `catalog.py` (scopes and
  events), `keys.py`, `auth.py` (keys, scopes, plan and company checks, rate limits), `errors.py`,
  `pagination.py`, `serializers.py`, `views.py`, `urls.py`, `docs.py` + `schema.py` (docs page
  and OpenAPI), `webhooks.py` (events, signing, sending, retries, turning off), `outbound.py`
  (address guard), `events.py` (what each event carries), `tasks.py`, `forms.py`,
  `settings_views.py`, `settings_urls.py`
- Events raised from `apps/crm/services.py`, `apps/inbox/services.py`, `apps/sales/services.py`,
  `apps/tickets/services.py`; `Message.Sender.API` and `Ticket.Source.API`; API messages counted in
  `apps/billing/limits.py` and `apps/reports/services.py`
- `config/settings/base.py` (REST framework, drf-spectacular, rate limit, Celery routes and two
  beat jobs: retries every minute, clean-up at 03:10), `config/urls.py`, `apps/core/middleware.py`,
  settings menu in `apps/company_admin/views.py`
- Templates: `templates/api/`; styles in `static/css/app.css`; Copy buttons in `static/js/app.js`
- `examples/api_example.py`, `examples/webhook_receiver.py`
- Tests: `tests/test_api.py` (24), `tests/test_webhooks.py` (15), API and webhook cases in
  `tests/test_isolation.py`
- New packages: djangorestframework, drf-spectacular, django-filter (`requirements/base.txt`)
