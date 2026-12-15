# Phase 6: WhatsApp, Messenger, Instagram and Telegram

The four messaging channels plug into the Phase 5 inbox. They use the same conversations,
composer, assignment rules and real-time events. Each company connects its own accounts in
**Settings → Channels**. Each company has its own Meta app, callback URL and verify token
(`apps/channels/meta_app.py`).

> **Honest status.** There are no real Meta or Telegram accounts behind this work yet. Every
> provider call is tested against **mocked HTTP responses** shaped like the providers' documented
> payloads (`httpx.MockTransport`), and the webhooks are tested with signed requests built the same
> way Meta and Telegram build them. The goal "each channel works both ways on staging" is **not
> done**: it needs a public HTTPS staging server, a Meta app in live mode with the permissions
> below, a WhatsApp Business number and a Telegram bot. The window rules **are** enforced and
> tested.

## Done when

| Goal | Status | How it is checked |
|---|---|---|
| Each channel works both ways | Code done, **mock-tested only** | `tests/test_channels.py` (inbound webhook → inbox, reply → provider call, statuses) |
| Window rules are enforced and tested | Done | `test_whatsapp_window_rules`, `test_whatsapp_send_view_enforces_the_window`, `test_messenger_inbound_profile_name_and_24h_tag`, `test_instagram_window_closes_after_24h`, `test_telegram_has_no_window` |
| Works on staging with real accounts | **Not done** | Needs the accounts and the setup below |

## Setup

In `.env` (see `.env.example`):

| Setting | What it is |
|---|---|
| `SITE_URL` | Public HTTPS address of the CRM; webhook URLs are built from it |
| `META_APP_ID` | Optional: a shared Meta app for companies that have none of their own |
| `META_APP_SECRET` | The secret of the shared app; checks `X-Hub-Signature-256` on `/webhooks/meta/` |
| `META_VERIFY_TOKEN` | The verify token of the shared app. Empty = `/webhooks/meta/` cannot be verified |
| `META_LOGIN_CONFIG_ID` | Optional, shared app only: for "Continue with Facebook" on the Messenger form (`apps/channels/meta_login.py`) |
| `META_GRAPH_URL` | Default `https://graph.facebook.com/v23.0` |
| `TELEGRAM_API_URL` | Default `https://api.telegram.org` |

In each company's Meta app (developers.facebook.com), by the company itself:

1. Add the products **WhatsApp**, **Messenger** and **Instagram**.
2. Webhook callback URL and verify token: copy both from the card **Your Meta app** on the connect page of
   Messenger, WhatsApp or Instagram. Type the App ID and App secret there too; **without the secret every
   webhook of the company is refused**.
3. Subscribe:
   - WhatsApp Business Account: `messages`.
   - Page: `messages`, `message_echoes`, `message_deliveries`, `message_reads`,
     `messaging_postbacks`.
   - Instagram: `messages`.
4. Permissions for live mode (App Review):
   - `whatsapp_business_messaging`, `whatsapp_business_management`;
   - `pages_messaging`, `pages_manage_metadata`, `pages_show_list`;
   - `instagram_basic`, `instagram_manage_messages`;
   - optionally the Human Agent feature for Messenger and Instagram.

Each company has its own webhook URL, `/webhooks/meta/<company id>/`, signed with its own App secret. What
arrives there can only reach that company's channels
(`test_an_app_cannot_reach_another_companys_channels`). Each entry is routed by its account id: the WhatsApp phone
number id, the Facebook page id or the Instagram account id. That id is the channel's
`external_id`, and one account can be connected to only one company
(`test_meta_webhook_for_another_companys_page_is_not_mixed`).

Every webhook body is saved first (`WebhookEvent`, de-duplicated by a hash of the body, because
Meta re-sends). It is answered at once and processed on the `inbound` queue with retries. Saved
bodies are deleted after a while by `purge-webhook-events`.

## WhatsApp Cloud API

- **Connect:** phone number ID, WhatsApp Business account ID, and a permanent system-user token.
  **Save and check** reads the number, its verified name and quality rating.
- **Inbound:** text, images, stickers, audio, video, documents, locations, shared contacts,
  button and list replies, and reactions (shown as the emoji). Media are downloaded on the
  `inbound` queue into private storage. Anything rarer (orders, system notices) shows as
  "(A message type the inbox cannot show yet: …)".
- **Statuses:** sent → delivered → read → failed, forward only. A late "delivered" never
  overwrites "read" (`test_whatsapp_status_updates_move_forward_only`).
- **Read receipts:** when an agent opens a conversation, the customer's last message is marked
  read at WhatsApp (blue ticks for the customer).
- **24-hour window:** free-form replies are allowed until 24 hours after the customer's last
  message. After that:
  - the side panel shows how long the window stays open; when it closes, the composer
    switches to **template only** by itself;
  - the server refuses free text too (the view and the service both check);
  - when the customer writes again, the composer reopens by itself.
- **Templates:** **Copy from WhatsApp** on the channel page syncs name, language, category,
  status and body. Only approved templates can be picked. The picker shows the variables
  `{{1}}…` as fields, with a live preview. Starting a new WhatsApp conversation always needs a
  template.

## Messenger and Instagram

- **Connect Messenger:** page ID and page access token. The check makes sure the token belongs to
  that page and subscribes the page to the app.
- **Connect Instagram:** the professional account ID, and the token of the Facebook page linked
  to it.
- The customer's name is fetched from the profile the first time they write.
- **24-hour window** like WhatsApp. With "Use the human agent tag" on (only if Meta approved
  it), replies are allowed up to 7 days and go out with `MESSAGE_TAG` / `HUMAN_AGENT`.
- **Echoes:** a reply typed in Meta Business Suite or the Instagram app shows in the inbox as
  "Sent elsewhere". An echo of a reply sent from this CRM is skipped. It is recognised by
  `app_id` = the company's App ID, or matched by message id if it arrives before our send call returns.
  This race was found in the Phase 5 live run and is fixed and tested
  (`test_echo_of_our_own_reply_is_not_saved_twice`,
  `test_echo_that_arrives_before_the_send_returns_is_merged`).

## Telegram

- **Connect:** paste the bot token from @BotFather. Saving checks the token (`getMe`) and calls
  `setWebhook` with:
  - the URL `<SITE_URL>/webhooks/telegram/<channel id>/`;
  - a random **secret token**. Telegram sends it back in `X-Telegram-Bot-Api-Secret-Token` on
    every update, and anything without the right secret is refused (403).
- Inbound: text, photos, documents, voice, audio, video and locations. Outbound: text and files
  (sent as photo, audio, video or document by type). Telegram has no reply window.
- Telegram cannot write first: a customer must start the bot. So Telegram is not offered under
  **New conversation**.

## Not built yet

- Meta **Embedded Signup** (connect with a Facebook login instead of pasting ids and tokens).
  Connecting by hand works for every channel.
- WhatsApp template **creation** inside the CRM. Templates are made and approved in WhatsApp
  Manager, then copied in.
- Sending interactive messages (buttons, lists), reactions or locations from the CRM. Received
  ones are shown, see above.

## Staging checklist (to close the open goal)

1. A server reachable over HTTPS, with `SITE_URL` set, the company's Meta app saved, and the
   Celery worker listening to `default,inbound,outbound`.
2. Webhook verified in the Meta app (Meta calls `GET /webhooks/meta/<company id>/` with the verify token).
3. Per channel: connect it in Settings → Channels, then:
   - write to it from a phone → the message appears in the inbox;
   - reply → it arrives on the phone, and the ticks move;
   - wait 24 h (or change `last_inbound_at` in the shell) → only templates are allowed.
4. Telegram: connect a test bot, send `/start` and a message, reply from the inbox.

## Files

- `apps/channels/adapters/meta.py` (WhatsApp, Messenger, Instagram), `adapters/telegram.py`.
- `apps/channels/webhooks.py` (`/webhooks/meta/<company id>/`, `/webhooks/telegram/<id>/`), `services.py`
  (routing, connect and check, template sync), `tasks.py`.
- `apps/inbox/services.py`: window rules `check_can_send`, `deliver`, echo handling.
- `templates/inbox/_composer.html` (template panel), `templates/inbox/_new_modal.html`,
  `templates/channels/settings/detail.html` (webhook info, templates table).
- Tests: `tests/test_channels.py`.
