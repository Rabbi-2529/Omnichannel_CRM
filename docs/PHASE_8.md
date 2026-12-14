# Phase 8: Campaigns and automation

Campaigns send one message to many contacts in the background. Automation rules act by themselves
when something happens in the inbox, the helpdesk or the pipeline. Both are plan features:
`campaigns` and `automation` (Growth and Business in the demo plans).

> **Honest status.** SMS campaigns were run end to end against a **local stand-in for sms_server**
> (no real SMS left the machine). Email and WhatsApp-template campaigns are tested with an
> in-memory mail server and a mocked Meta API only; they have not been sent through a real
> mailbox or a real WhatsApp Business number.

## Done when

| Goal | Status | How it is checked |
|---|---|---|
| A 10,000-recipient SMS campaign runs in the background | Done | `tests/test_campaigns.py::test_ten_thousand_sms_campaign_skips_opted_out_and_counts_right` |
| It skips opted-out contacts | Done | Same test: 500 who said no (STOP or the link) are skipped, and no SMS goes to their numbers |
| It shows correct totals | Done | Same test: 10,000 recipients, 9,350 sent, 650 skipped (500 said no, 100 no number, 50 shared numbers), then 9,350 delivered. The preview counts 9,350 too |
| Campaigns run on their own queue | Done | `test_campaigns_run_on_their_own_queue` (`apps.campaigns.tasks.*` → `campaigns`) |
| Seen in the browser | Done | One SMS campaign to the demo contacts through the local stub (see "Checked live") |

## Campaigns

- **Channels**: SMS (through the company's sms_server account), email (the company's own SMTP),
  WhatsApp (an approved template only, since a campaign starts outside the 24-hour window).
- **Audience**: every contact, a saved contact view (Phase 4), or contacts with a tag. The audience
  is frozen when the campaign starts.
- **Text**: `{name}`, `{first_name}` and `{company}` are filled in for each contact. SMS shows the
  length and number of parts. WhatsApp templates take one value per `{{1}}`, `{{2}}`, …
- **Preview** on the draft page, with the first contact's values. It also shows **how many will
  get it**, counted the same way as the real send.
- **Test send** to one number or email. It is not counted in the report.
- **Send now or schedule.** The `campaigns-due` beat job starts scheduled campaigns every minute.
- **Speed limit**: messages per minute (10 to 1000). Each batch sends at most that many and then
  waits a minute. Live chat is never slowed down, because campaigns use their own Celery queue.
- **Pause, resume, cancel**, and **copy** a finished campaign to send it again.

### Who is skipped

Each contact becomes one recipient row with a status. These are skipped, each with its reason:

1. **No address**: no mobile (SMS, WhatsApp) or no email.
2. **Said no**: the contact, **or any contact with the same number or email**, opted out on this
   channel. A "no" holds for the address, so a duplicate contact record cannot bring the messages
   back. A "no" on one channel does not stop the others.
3. **Same address**: a number or email shared by several contacts gets one message.

### Sending

- **SMS**: identical texts go to sms_server in groups of 100 numbers per call. Texts that differ
  per contact (a name, a personal unsubscribe link) go one call each. Errors from sms_server are
  read by their code: no balance pauses the campaign and tells its creator; a refused group is
  marked failed.
- **Delivery reports**: the `campaign-sms-reports` beat job (every 2 minutes) asks sms_server for
  the reports of the last 2 days and updates the rows in bulk. Totals are always counted again
  from the rows.
- **Email**: one SMTP login per batch. Each email has the personal unsubscribe link at the bottom
  and the `List-Unsubscribe` / `List-Unsubscribe-Post: List-Unsubscribe=One-Click` headers that
  mail apps show as an unsubscribe button.
- **WhatsApp**: the template is sent with the contact's values. 20 failures in a row stop the
  campaign (that points to the account, not the numbers).
- `campaign-stuck-recipients` (every 5 minutes) marks rows that stayed "sending" for 10 minutes as
  "not sure it was sent".

### Opt-out and replies

- **STOP keyword**: a customer message that is only `STOP`, `STOPALL`, `UNSUBSCRIBE`, `CANCEL`,
  `END`, `QUIT`, `বন্ধ` or `বন্ধ করুন` opts them out of campaigns on that channel. `START`,
  `UNSTOP`, `SUBSCRIBE` or `চালু` allow them again. The conversation shows the event.
- **Unsubscribe link**: `/u/<code>/`, one per recipient. Opening it only asks; the button opts
  out. The one-click POST from mail apps opts out at once (no CSRF token, by design).
- **By hand**: the contact page has Stop / Allow for each channel. Allowing again asks first.
- **Campaigns → Opt-outs** lists everyone who said no, how and when.
- **Replies** land in the normal inbox. A reply within 7 days counts for the campaign. The
  recipient row shows "replied" and the conversation shows which campaign it answers.

### Report

The campaign page updates live while sending: done / total, sent, delivered, not sent, skipped,
replies and opt-outs. The recipient table can be filtered by status (including "replied") and
searched by name or number.

## Automation

### Rules

A rule is **when** → **if** (conditions) → **then** (actions). Rules run from top to bottom within
each "when", and can be reordered, switched off, or set to stop the rules after them.

**When**: a customer sends a message · a new conversation starts · a conversation is quiet for a
while (minutes) · a ticket is created · a deal moves to another stage · a contact is added.

**If** (all or any of): message text (contains, does not contain, is exactly, starts with, has
any of these words), channel type, channel, inside or outside business hours, assigned or not,
team, priority, last message from (customer or us), contact tag, contact stage, contact source,
ticket category, ticket subject, deal pipeline, deal stage, deal value (at least, at most).

**Then**: assign to a person · send to a team · give to the next free person · tag the
conversation · tag the contact · set the contact stage · reply to the customer · set the
priority · create a ticket · resolve the conversation · notify (the assignee, the managers or a
person) · call a webhook.

The builder (Automation → New rule) only offers conditions and actions that fit the chosen
"when". The server checks every item again, including that each person, team and tag belongs to
the company.

Each run is logged (Automation → Last runs) with the result of every action. A failed action does
not stop the next one.

A rule that changes something can set off other rules once. Deeper chains stop
(`MAX_DEPTH = 2`), so rules cannot loop.

### Webhooks

- POST JSON: `event`, `rule`, `company`, `at`, and `data` (contact, conversation, message,
  ticket, deal).
- Signed: `X-Signature: sha256=<HMAC of the body with the rule's secret>`.
- Sent from the `outbound` queue, retried after 30 s, 5 min and 30 min.
- Only `https://` addresses on the public internet. Addresses that resolve to private, loopback,
  link-local or reserved IPs are refused, both when the rule is saved and again before each call,
  and redirects are not followed. For local testing only, `AUTOMATION_ALLOW_PRIVATE_WEBHOOKS=True`
  lifts this.

### Inbox helpers

- **Welcome message**: sent to the first message of a new conversation inside business hours.
  The away message (Phase 5) covers the time outside. Neither is sent on email.
- **Keyword routing**: a rule "a customer sends a message" + "has any of these words" + "send to a
  team".
- **Auto-resolve**: Settings → Inbox, "Resolve conversations nobody wrote in for (hours)". Only
  conversations whose last message was ours. The `inbox-idle-resolve` job runs every 10 minutes.
- **Quiet conversations**: the `automation-idle` job (every 5 minutes) runs the "quiet for a while"
  rules once per quiet spell.
- **Menu bot**: "Press 1 for sales, 2 for support". Only new conversations that nobody has taken
  get it. The answer (the number or the name) sends the conversation to that team, and
  auto-assign picks a person. After two wrong answers the bot steps aside. Never on email.

## Checked live (dev server, demo company)

- SMS campaign "December offer (stub test)" through the local sms_server stand-in:
  - The preview filled in the first contact's name and added the "Stop:" link.
  - On launch the page switched to the live report: 10 in the audience, 6 sent, and 4 skipped
    (3 without a number, 1 sharing a number with another contact). The report job later marked
    all 6 delivered.
- The unsubscribe link, in Bangla: opening it only asked; the button opted the contact out. The
  next campaign's preview then skipped both contact records that share that number.
- Not clicked through in the browser: the automation rule builder, because the browser session
  needs a login. Its page and server checks are covered by `tests/test_automation.py`.

## Settings and jobs

| Setting | Default | What it does |
|---|---|---|
| `AUTOMATION_ALLOW_PRIVATE_WEBHOOKS` | `False` | Lets webhooks call private addresses. Local testing only |

| Beat job | Every | Task |
|---|---|---|
| `sla-check` | 1 min | SLA warnings and breach alerts (Phase 7) |
| `campaigns-due` | 1 min | Start scheduled campaigns |
| `campaign-sms-reports` | 2 min | SMS delivery reports |
| `campaign-stuck-recipients` | 5 min | Rows stuck in "sending" |
| `automation-idle` | 5 min | "Quiet for a while" rules |
| `inbox-idle-resolve` | 10 min | Auto-resolve |

Run a worker that listens to the `campaigns` queue, for example:

```
celery -A config worker -Q default,inbound,outbound,campaigns,imports
```

In production, give `campaigns` its own worker so a big send never waits behind live chat, and the
other way round.

## Files

- `apps/campaigns/` (models, services, tasks, views, `templatetags/campaigns.py`),
  `templates/campaigns/`.
- `apps/automation/` (models, `engine.py`, `bot.py`, forms, tasks, views), `templates/automation/`.
- Channel adapters: `sms.send_bulk` / `report_many`, `meta.send_template`, `email.send_plain` /
  `smtp_connection`.
- Tests: `tests/test_campaigns.py`, `tests/test_automation.py`.
