# Phase 5: Unified inbox, website chat, SMS and email

Every customer message, whatever channel it came from, lands in one inbox. Agents answer from
one composer, and everything they see is pushed over the WebSocket the moment it happens: new
messages, ticks, typing, who took a conversation, unread counts. Nothing in the browser polls.

The same phase also replaced the browser's own date and time boxes with one themed calendar
(flatpickr) everywhere in the panels.

## Done when

| Goal | How it is checked |
|---|---|
| A visitor chats live with an agent | `tests/test_live_chat.py::test_visitor_and_agent_chat_live` (two real WebSockets: pre-chat form, typing both ways, reply, read tick, notes stay hidden, history on return) and in the browser (below) |
| Email and SMS conversations appear in the inbox | `tests/test_channels.py` (SMS send, delivery report, failure, balance; email parsing, threading, SMTP send) and in the browser against local stand-ins (below) |
| Two agents see each other's changes at once | `test_two_agents_see_each_others_changes` and in the browser (below) |
| No company reaches another's conversations, files, channels or canned replies | `tests/test_isolation.py` (a case for every new URL that takes an id), `test_other_company_cannot_reach_a_conversation`, `test_meta_webhook_for_another_companys_page_is_not_mixed` |

**Checked in the browser** (dev server, Celery worker and beat running, 13 Dec 2026):

- The chat bubble on a test page served from **another origin** (`127.0.0.1:8777`). Pre-chat
  form, first message, the agent's reply arriving in the bubble without a reload, the visitor's
  answer, the read tick, page tracking (`/pricing` via `pushState`, 5 pages seen) shown live in
  the agent's side panel ("on the site now").
- A reply typed in the inbox reached the visitor's bubble live. Internal notes did not.
- A second agent (acting through the same services the web pages call) took the conversation,
  set it to Urgent and wrote two notes. The open inbox page showed all of it without a reload.
- SMS through a **local stand-in** for the sms_server API (never the real one): a Bangla +
  English reply was sent (`campaign_id` stored), and the delivery-report poll then marked it
  *delivered*.
- Email: a real RFC 822 message with HTML and a `<script>` was parsed (the script was removed),
  and the reply went to a **local SMTP sink** with `Re:` subject, `In-Reply-To`, `References`
  and the signature.
- The themed calendar in the snooze menu: a picked date and time snoozed the conversation
  ("Snoozed · 15 Dec, 12:00").
- The dashboard's inbox card and the channel settings pages (list, website chat with live
  preview).

That run found and fixed six problems (all have tests now where a test can see them): the chat
frame painted a white box on some pages (colour-scheme mismatch); a race with Meta "echoes" could
leave a reply stuck as *Sending* (see Phase 6); a reply whose send task died stayed *Sending* for
ever (now a sweep marks it *Not sent*); the signature line `-- ` was doubled when the company
typed it too; the embed hint lost its `</body>`; the conversation header hid the customer's name
in narrow windows.

## Pages

| Page | Permission | What it does |
|---|---|---|
| Inbox `/app/inbox/` | `inbox.view_assigned` (own + unassigned of own teams), `inbox.view_team`, `inbox.view_all` | Three panes: list, conversation, customer. Folders Mine / Unassigned / All with live counts; status, channel and unread filters; search by name, number or text |
| Conversation | as above; `inbox.reply` to write | Thread with day separators, events ("Rahim took it"), ticks, failed messages with **Try again**, older messages on scroll, full emails in a sandboxed frame |
| Header actions | `inbox.assign` for anyone, otherwise **Take it** | Assign / transfer, team, Resolve, Reopen, snooze (1 h, 3 h, tomorrow morning, next week, or a picked time), pending, mark unread, priority |
| Composer | `inbox.reply` | Reply or internal note; emoji; files (pick, paste, drag); `/` for canned replies (`{name}`, `{first_name}`, `{agent}`); `@` to mention a colleague in a note; SMS part counter and cost; drafts kept per conversation; WhatsApp template picker when only templates may be sent |
| New conversation | `inbox.reply` | From the inbox or a contact page: pick a contact and a channel that may write first (SMS, email, WhatsApp with a template) |
| Settings → Channels | `settings.channels` | Connect, check, turn off, remove (only without conversations); website chat look, questions and allowed websites with a live preview |
| Settings → Inbox | `settings.company` | Who gets new conversations, online-only, sticky, reopen window, unassigned alert, away message |
| Settings → Canned replies | `settings.canned` | Shortcut, title, text; shared or private |
| Dashboard card | `inbox.view_assigned` | Open, nobody assigned, mine, resolved today, average first reply (7 days); live |

## Real time

Events go to the company group, or to one user; pages listen with `crmRealtime.on(...)`. They
carry ids only (no message text), except `inbox.alert`; pages load the text through views that
check permissions.

| Event | Payload | Who reacts |
|---|---|---|
| `inbox.message` | `conversation, message, direction, note` | list, open thread (fetches only what is new with `?after=`), counts, menu badge |
| `inbox.status` | `conversation, message, status, error` | the bubble's ticks |
| `inbox.removed` | `conversation, message` | the bubble disappears (a duplicate Meta echo) |
| `inbox.conversation` | `id, what, status` | list, header, side panel, dashboard card |
| `inbox.typing` | `conversation, user_id, name, note, stopped` (or `visitor`) | "… is typing" in the list and the thread |
| `inbox.visitor` | `id, conversation` (ids only) | the side panel reloads the visitor's page |
| `inbox.alert` (one user, only people who may see the conversation) | `conversation, name, preview, channel` | toast, sound, desktop pop-up when the tab is hidden |
| `channels.changed`, `inbox.canned` | | settings lists |

After a reconnect the open thread asks for everything after the last message it has, so nothing
is lost while the socket was down.

## Who gets a new conversation

Settings → Inbox (company) or the team's own "auto-assign" switch:

- **Manual**: nobody; people take conversations (Unassigned folder).
- **Round-robin**: in turn. **Least busy**: the fewest open conversations. Both respect each
  person's chat limit (their user page).
- **Online only**: only people connected right now and set to Available.
- **Sticky**: a returning customer goes back to the same person, if they can take it.
- A customer who writes within *reopen hours* of a resolved conversation reopens it; later
  messages start a new one.
- Outside business hours the away message is sent once (at most every 12 hours, not for email).
- People who may assign (`inbox.assign`) are warned when a conversation waited longer than
  *unassigned alert* minutes with nobody on it.
- Deactivating a user hands their open conversations to the person chosen (or back to Unassigned).

## Website chat

Embed: `<script src="<SITE_URL>/widget/<key>.js" async></script>` before `</body>`.

- The script draws an iframe from the CRM in a corner. The chat inside talks to
  `wss://<host>/ws/widget/<key>/`.
- **Allowed websites** (one per line, subdomains included) go into the frame's
  `Content-Security-Policy: frame-ancestors`. Empty means any website.
- Each visitor gets a random token, stored in the browser (localStorage of the frame). Only its
  hash is saved. The token brings the history back on the next visit. Browsers keep it per
  website.
- The visitor's details come from the pre-chat form (each field off / optional / required). An
  email or mobile typed there is **not** trusted to link the visitor to an existing contact (see
  `test_visitor_typing_someone_elses_email_is_not_linked_to_them`).
- Limits: 30 messages per 10 seconds per socket (close code 4429), 30 new visitors per IP per
  hour, 10 MB files of safe types (no SVG/HTML/scripts). A closed or unknown widget closes with
  4404/4410.
- Visitor files are served through signed links (30 days). Agent-side files are served only
  after a permission check.
- Single-page websites: the loader notices `pushState`/`replaceState`/`popstate` and reports the
  new page.
- Agents see the visitor's current page, browser, pages seen and IP, live.

## SMS (sms_server API)

- Connect with the API address (e.g. `https://sms.example.com/api/v1`), API key, sender ID,
  masking yes/no, and optionally your price per part. **Save and check** asks for the balance.
- Parts: 160 / 153 for plain text, 70 / 67 for Bangla or emoji (`sms_parts`). The composer shows
  characters, parts and the cost before sending. Masking senders allow 500 characters at most.
- Sending runs on the `outbound` queue. The gateway's `campaign_id` is kept. Every 2 minutes the
  `sms-reports` job asks for delivery reports and moves messages to *delivered* or *failed*.
- The gateway's error codes become readable reasons (wrong key, no balance, sender ID not
  allowed, account suspended…).
- Inbound SMS: the sms_server API does not push replies yet. When it does, they go through
  `inbox.receive` like every other channel.

## Email (IMAP + SMTP)

- One mailbox per channel: IMAP for receiving (polled every minute, by UID, `UIDVALIDITY`
  respected), SMTP for sending. Security none / SSL / STARTTLS. Use app passwords for
  Gmail/Outlook.
- Threading: `Message-ID`, `In-Reply-To` and `References`. A reply to an earlier email joins its
  conversation; replies go out with `Re:` and the right headers.
- HTML is cleaned with nh3 (no scripts, styles, forms, event handlers) before it is stored, and
  shown in a sandboxed frame. The plain text is used in the list and in search.
- Attachments go to private storage. The signature (`{agent}` = the person answering) is added
  under every reply, with one `-- ` line.

## Background jobs (Celery)

| Queue | Tasks |
|---|---|
| `inbound` | webhook events, email polling, attachment downloads |
| `outbound` | sending (retries after 10 s, 60 s, 5 min for network trouble; then *Not sent* with the reason), read receipts to providers |
| `default` | scheduled jobs below |

| Schedule | Job |
|---|---|
| every minute | `email-poll`, `inbox-wake-snoozed`, `inbox-unassigned-alerts` |
| every 2 minutes | `sms-reports` |
| every 5 minutes | `inbox-stuck-messages`: a reply still *Sending* 15 minutes later (a worker stopped half-way) becomes *Not sent*, so the agent sees it and can retry |
| daily | `purge-webhook-events` |

Run a worker that listens to all of them:

```powershell
.venv\Scripts\celery.exe -A config worker -l info -P solo -Q default,inbound,outbound,campaigns,imports
```

## Calendar

Every `<input type="date">`, `datetime-local` and `time` in the panels becomes a flatpickr
calendar that follows the user's colours, corner radius and dark mode, in English or Bangla, with
**Today/Now** and **Clear**. In menus and dialogs it stays inside them, and it moves left when it
would run off the screen. Add `data-no-picker` to keep the browser's own box.

## Files

- `apps/inbox/` models (Conversation, Message, Attachment, ConversationEvent, CannedResponse),
  `services.py` (receive, send, deliver, assign, status, auto-assign, alerts, stats), views,
  `tasks.py`, template tags.
- `apps/channels/` ChannelAccount, WebWidget, Visitor, MessageTemplate, WebhookEvent; `adapters/`
  (sms, email, meta, telegram, webchat); `webhooks.py`; `widget.py`, `widget_views.py`,
  `consumers.py` (visitor socket); `settings_views.py`, `forms.py`.
- `templates/inbox/`, `templates/channels/settings/`, `templates/widget/` (loader and frame).
- `static/js/inbox.js`, `static/widget/chat.js` + `chat.css`, `static/js/notifications.js`,
  `static/js/ui.js` (calendar), `static/css/app.css` (inbox and channel settings).
- Tests: `tests/test_inbox.py`, `tests/test_live_chat.py`, `tests/test_channels.py`,
  `tests/test_isolation.py`.

## Next

Phase 6 (WhatsApp, Messenger, Instagram, Telegram) was built together with this phase:
[PHASE_6.md](PHASE_6.md).
