# Connecting channels

A channel is a place your customers write from: your website, email, SMS, WhatsApp, Facebook
Messenger, Instagram or Telegram. Every message from every channel arrives in the same inbox, the
moment it is sent.

This guide gives the rules and the steps for each channel. Channels are connected in **Settings →
Channels → Connect a channel**, by the owner or anyone whose role may "Manage channels".

## Before you start

- **Your plan must include the channel.** A channel your plan does not include is marked "Not in
  your plan". Each plan also allows a number of channels. To get more, ask the platform team for
  a bigger plan.
- **One account, one company.** A Facebook page, WhatsApp number, Instagram account or Telegram
  bot can be connected to one company only.
- **Secrets stay hidden.** Passwords, keys and tokens are never shown again after saving. To keep
  the saved one, leave the box empty when you edit the channel.
- **Each channel has a status:**
  - *Connected*: it works.
  - *Needs attention*: the last check or send failed; the channel page says why.
  - *Turned off*: nothing is received or sent.

  **Check now** tests the channel again.

- **Meta and Telegram change their screens from time to time.** If a name below differs, look
  for the nearest match.
- **Turn off, do not remove.** A channel that has conversations cannot be removed, so your
  history is never lost. Turn it off instead.
- **Team for new conversations.** Each channel can send its new conversations to one team, for
  example WhatsApp to "Sales" and email to "Support".

| Channel | What you need | Who connects it | Can you write first? | Time limit for replies |
|---|---|---|---|---|
| Website chat | Nothing | You | No, the visitor starts | None |
| Email | A mailbox with IMAP and SMTP | You | Yes | None |
| SMS | An SMS account: API key and sender ID | You | Yes (sending only) | None |
| WhatsApp | A WhatsApp Business account, a number and your Meta app | You | Only with an approved template | 24 hours, then templates only |
| Messenger | A Facebook page and your Meta app | You | No | 24 hours (7 days with the human agent tag) |
| Instagram | An Instagram professional account, linked to your Facebook page, and your Meta app | You | No | 24 hours (7 days with the human agent tag) |
| Telegram | A bot made with @BotFather | You | No, the customer starts | None |

## Website chat

A chat button on your website. Visitors write to you without leaving the page.

1. **Connect a channel → Website chat**. Give it a name and click **Create**.
2. On the channel page, set how it looks:
   - title, greeting and button text;
   - colour and corner;
   - the message shown when nobody is online;
   - whether visitors see your agents' names;
   - its language.
3. **Before the chat:** choose whether to ask for the visitor's name, email and mobile. For each
   one: *Do not ask*, *Ask, not required* or *Required*.
4. **Websites that may show the chat:** write your website addresses, one per line, without
   `https://`, for example `yourcompany.com`. Subdomains are included.
   - Always fill this in. Left empty, the chat works on **any** website, including someone
     else's.
5. **Put the chat on your website:** click **Copy** and paste the code just before `</body>` on
   every page.
   - In WordPress, Wix, Shopify and similar builders, use the setting for "custom code in the
     footer".
6. **Test it:** open your website, click the chat button and write. The message appears in the
   inbox at once.

**Rules**

- Visitors can send files of up to 10 MB of safe types (pictures, PDF, Office files). Programs
  and scripts are refused.
- An email or mobile number a visitor types is **not** trusted to join them to an existing
  contact. Anyone can type someone else's email. An agent links them by hand after checking.
- The visitor's browser remembers the chat, so they see the history when they come back.

## Email

Customers write to your mailbox, and you answer from the inbox. The answer goes out by email in
the same thread.

**You need:** a mailbox that allows **IMAP** (to receive) and **SMTP** (to send).

- Use a shared mailbox such as `support@yourcompany.com`, not a personal one. The CRM takes in
  every new email that arrives in its folder.

**Steps**

1. **Connect a channel → Email**.
2. Fill in the fields:
   - **Email address**: the mailbox customers write to.
   - **Name on sent emails**: for example "Your Company Support".
   - **Receiving (IMAP):** server, port, security, user name, password and folder (normally
     `INBOX`).
   - **Sending (SMTP):** server, port, security, user name and password.
   - **Signature** (optional): added under every reply; `{agent}` becomes the name of the person
     answering.
3. Click **Connect and check**. Both logins are tested, and you see which one fails.
4. **Test it:** send an email to the mailbox from another address. It appears in the inbox within
   about a minute. Reply from the inbox.

| Mailbox | IMAP | SMTP | Password |
|---|---|---|---|
| Gmail / Google Workspace | `imap.gmail.com`, 993, SSL/TLS | `smtp.gmail.com`, 587, STARTTLS | An **app password**: turn on 2-Step Verification in your Google account, then make an app password |
| Your website hosting (cPanel and similar) | `mail.yourdomain.com`, 993, SSL/TLS | `mail.yourdomain.com`, 465 SSL/TLS or 587 STARTTLS | The mailbox password |
| Others | See your provider's help page for "IMAP and SMTP settings" | | |

**Rules**

- New emails are fetched **every minute**. Emails that were already in the mailbox before you
  connected it are **not** taken in.
- Replies stay in the same thread, and a customer's answer to an old email joins its
  conversation.
- Scripts and forms inside emails are removed before they are shown, so an email cannot run
  anything in the CRM.
- Files you send can be up to 15 MB each.
- **Microsoft 365 and Outlook.com usually do not work.** Microsoft has mostly switched off
  password login for IMAP and asks for a sign-in the CRM does not support yet. Use another
  mailbox.
- Never choose security *None*: the password would travel unencrypted.

## SMS

For sending SMS to customers: notifications, follow-ups and campaigns.

**You need:** an account with the SMS gateway, with its **API key** and an approved **sender
ID**.

1. **Connect a channel → SMS**.
2. Fill in:
   - **SMS API address**: the gateway's API address, for example
     `https://sms.example.com/api/v1`.
   - **API key**: from your SMS account's Developer / API settings.
   - **Sender ID**: the masking name or non-masking number your SMS account allows.
   - **This is a masking sender ID (a name):** tick it if the sender ID is a name.
   - **Price per SMS part** (optional): your rate in taka. Agents then see the cost before
     sending.
3. Click **Connect and check**. It reads your SMS balance.

**Rules**

- **Customers' SMS replies do not come into the inbox yet.** The SMS gateway does not pass them
  on. SMS is for sending.
- Delivery reports are fetched every 2 minutes and update each message's status.
- How long one SMS part can be:
  - plain English text: 160 characters, or 153 each when a message needs several parts;
  - Bangla or emoji: 70 characters, or 67 each.

  The composer shows the parts and the cost before you send.

- A masking (name) sender allows at most 500 characters per message.
- Campaigns skip everyone who asked to stop receiving them.

## Your Meta app

WhatsApp, Messenger and Instagram reach the CRM through **your company's own Meta app**. You set it up
once, for all three.

- The CRM makes a **Callback URL** and a **Verify token** for your company. No other company has the
  same ones.
- You copy these two into your Meta app, and copy the app's **App ID** and **App secret** back.
- Everything is on one card, **Your Meta app**. It is on the connect page of WhatsApp, Messenger and
  Instagram.

**Steps**

1. On developers.facebook.com, open **My Apps → Create app**. Add what you need: Messenger, WhatsApp,
   Instagram.
2. In the CRM, open **Settings → Channels → Connect a channel** and choose the channel.
3. In the Meta app, open **App settings → Basic**. Copy the **App ID** and the **App secret** into part 2
   of the card and click **Save Meta app**. The card shows "Linked".
4. Copy the **Callback URL** and the **Verify token** from part 1 into the Meta app and click **Verify and
   save**:
   - Messenger: **Messenger API Settings → Configure webhooks**;
   - WhatsApp: **WhatsApp → Configuration**;
   - Instagram: **Instagram settings → Configure webhooks**.
5. Subscribe to the fields:
   - Messenger: `messages`, `message_echoes`, `message_deliveries`, `message_reads` and
     `messaging_postbacks`;
   - WhatsApp and Instagram: `messages`.
6. Only for Messenger's **Continue with Facebook** button: copy **Address for "Continue with Facebook"**
   into **Facebook Login for Business → Settings → Valid OAuth Redirect URIs**.

**Before real customers can write to you**

- A new Meta app works only for people with a role on it (admin, developer or tester). That is enough to
  test.
- For everybody else, Meta wants to verify your business and approve the app (**App Review**). Ask for
  advanced access to `pages_messaging`, `pages_manage_metadata` and `pages_show_list`; for Instagram also
  `instagram_basic` and `instagram_manage_messages`. Then switch the app to **Live**.

**Keep the App secret secret.** Never send it in a chat or an email. If you make a new one in Facebook, save
it on the card at once: until then, messages are refused.

## WhatsApp

WhatsApp is connected through **Meta's WhatsApp Business Platform (Cloud API)**. Read these
rules first:

- **This is not the WhatsApp Business phone app.** A number that is used in the WhatsApp or
  WhatsApp Business app on a phone cannot be connected. Use a new number, or delete the number
  from the phone app first. A number can be in the app and the CRM at the same time only through
  Meta's "Embedded Signup", which this CRM does not have yet.
- **Meta charges for template messages.** You need a payment method in WhatsApp Manager.
- **Your display name must be approved by Meta.** It must match your business. Meta may ask you
  to verify your business.

**Steps**

1. Set up **Your Meta app** (above) and have a **Meta Business account** for your company
   (business.facebook.com).
2. In **WhatsApp Manager**:
   - create a **WhatsApp Business account**;
   - add your phone number and verify it with the code Meta sends by SMS or call;
   - set the display name;
   - add a payment method.
3. Make a token that does not stop. In **Meta Business settings → Users → System users**:
   - add a system user and give it your WhatsApp account and your Meta app;
   - click **Generate token**, choose your app, expiry: never;
   - permissions: `whatsapp_business_messaging` and `whatsapp_business_management`.

   Do not use the temporary token on the API Setup page: it stops after 24 hours.
4. **Settings → Channels → Connect a channel → WhatsApp.** Fill in the phone number ID, the
   WhatsApp Business account ID (both are shown in WhatsApp Manager) and the token, then click
   **Connect and check**.
   - It shows "Connected:" with the number and your business name.
   - It also tells Meta to send this number's messages to the CRM.

**Templates**

- Create message templates in **WhatsApp Manager → Message templates** and wait for Meta to
  approve them.
- Then open the channel's page in the CRM and click **Copy from WhatsApp**. Only approved
  templates can be chosen.
- Templates can't be made inside the CRM yet.

**Test it:** send a WhatsApp message to your number from a phone. It appears in the inbox. Reply,
and the ticks show sent, delivered and read.

**Rules**

- **24-hour window:**
  - You can reply freely for 24 hours after the customer's last message.
  - After that, only an approved template can be sent. The composer switches to templates by
    itself.
  - When the customer writes again, free replies open again.
- **Writing first** (a new conversation or a campaign) always needs an approved template.
- Opening a conversation marks the customer's message as read (blue ticks).
- Files you send can be up to 16 MB each.
- **Keep your quality rating high.** It is shown on the channel page. Send templates only to
  people who agreed to hear from you, and respect "stop" requests. Many blocks or reports lower
  the rating, and Meta can limit the number.

## Messenger

Messages to your **Facebook page** arrive in the inbox.

**The quick way: Continue with Facebook**

1. Set up **Your Meta app** (above).
2. Open **Settings → Channels → Connect a channel → Messenger** and click **Continue with
   Facebook**.
3. Log in with a Facebook account that has full control of the page. Choose the page and leave all
   permissions on.
4. Back in the CRM, choose the page from the list and click **Connect and check**. It shows
   "Connected:" with the page name.

- The button is grey until you have saved your Meta app (see **Your Meta app** above).
- Until Meta has approved your app, only people with a role on the app can use the button.
- The token belongs to the person who logged in. It stops when they change their Facebook password or
  lose the page. Press the button again and choose the same page: it gets a new token and keeps its
  conversations.

**The other way: a token that does not depend on one person**

1. In **Meta Business settings → Users → System users**, add a system user. Give it your page and your Meta
   app.
2. Generate a token for your app with `pages_messaging`, `pages_manage_metadata` and `pages_show_list`.
3. Turn it into a **page access token**:
   - Open Meta's **Graph API Explorer** and choose your app.
   - Paste the system-user token.
   - Run `GET <page ID>?fields=access_token` and copy the `access_token` from the answer.
4. **Settings → Channels → Connect a channel → Messenger.** Fill in the Facebook page ID and the page
   access token, then click **Connect and check**.
   - It shows "Connected:" with the page name.
   - It also tells Meta to send the page's messages to the CRM.
   - "This token belongs to another page" means it is the token of a different page.

The **page ID** is shown in Meta Business settings → Pages, and on the page under About → Page
transparency.

**Test it:** write to your page from a personal Facebook account. The message appears in the
inbox.

**Rules**

- **The customer writes first.** Messenger does not let a page start a conversation.
- **24-hour window:** you can reply for 24 hours after the customer's last message.
- **Up to 7 days with the human agent tag:**
  - Tick "Use the human agent tag" only after Meta approved the "Human Agent" permission for your
    Meta app.
  - Use it only for real answers by a person, never for advertising.
- A reply typed in Meta Business Suite also appears in the inbox, marked "Sent elsewhere".
- Files you send can be up to 25 MB each.

## Instagram

Direct messages to your **Instagram account** arrive in the inbox.

**Steps**

1. Set up **Your Meta app** (above).
2. Your Instagram account must be a **professional account** (Business), linked to your
   **Facebook page**. Link it in the page's settings, under Linked accounts → Instagram.
3. In the Instagram app, turn on access for the CRM: **Settings → Messages and story replies →
   Message controls → Connected tools → Allow access to messages**.
4. Make a page access token as for Messenger (the other way). Its system-user token also needs
   `instagram_basic` and `instagram_manage_messages`.
5. **Settings → Channels → Connect a channel → Instagram.** Fill in the Instagram professional account ID and
   the page access token, then click **Connect and check**. It shows "Connected: @yourname". The account ID is
   shown in Meta Business settings → Accounts → Instagram accounts.

**Test it:** send a direct message to your account from another Instagram account. It appears in
the inbox.

**Rules**

- **The customer writes first.**
- **24-hour window**, or 7 days with the human agent tag, the same as Messenger.
- Files you send can be up to 8 MB each.
- A reply typed in the Instagram app also appears in the inbox, marked "Sent elsewhere".

## Telegram

Customers write to your company's **Telegram bot**.

1. In Telegram, open **@BotFather** and send `/newbot`:
   - the **name** customers see, for example "Your Company Support";
   - a **username** that ends in `bot`, for example `yourcompany_support_bot`.

   BotFather answers with a **token**.

2. Optional, in BotFather:
   - `/setuserpic` for a picture;
   - `/setdescription` for the text people see before they start the bot.
3. **Connect a channel → Telegram.** Paste the token and click **Connect and check**. The bot is
   connected, and messages to it arrive at once.
4. Share your bot's link, `t.me/<username>`, on your website, Facebook page and receipts.

**Rules**

- **The customer writes first.** They open the bot and press **Start**. A bot cannot write to
  someone who has not started it.
- No time limit for replies.
- **One bot, one place.** Telegram delivers a bot's messages to one address only. If the same
  bot is connected to another system later, the CRM stops receiving its messages.
- **Keep the token secret.** If it leaks, send `/revoke` to BotFather and paste the new token
  into the channel.
- Files you send can be up to 50 MB each.

## If something does not work

| What you see | What to do |
|---|---|
| "Not in your plan" | Ask the platform team for a plan that includes the channel |
| Email: login failed | Check the user name and password. For Gmail, use an app password. For Microsoft mailboxes, see the email rules above |
| Email: nothing arrives | Check the folder name (normally `INBOX`). Only emails that arrive after connecting are taken in |
| SMS: wrong key, no balance or sender ID not allowed | Fix it in your SMS account, then click **Check now** |
| WhatsApp: you cannot send free text | The 24-hour window is closed: send an approved template |
| WhatsApp: no templates to choose from | Create them in WhatsApp Manager, wait for approval, then click **Copy from WhatsApp** |
| Messenger: "This token belongs to another page" | The token is for a different page: make one for the right page |
| "Facebook does not accept this App ID and App secret together" | Copy both again from App settings → Basic of the same Meta app |
| Facebook: "The callback URL or verify token couldn't be validated" | Copy both again with the **Copy** buttons. Each company has its own: do not use another company's |
| Messenger, Instagram or WhatsApp: messages do not arrive | Check that **Your Meta app** shows "Linked", that Facebook saved the Callback URL and that you subscribed to the fields. Before Meta's App Review only people with a role on the app can write |
| Telegram: messages stopped arriving | The bot was probably connected somewhere else. Open the channel and click **Save and check** again |
| *Needs attention* on a channel | Open the channel: it shows the last error |

## For the platform team: one-time setup

Done once, for every company:

1. **A public https:// address.**
   - The CRM must run on its domain, with `SITE_URL` set to it, and the workers and beat running.
   - Website chat, WhatsApp, Messenger, Instagram and Telegram reach the CRM over the internet,
     so they cannot work on a computer that is not reachable.
   - Email and SMS sending work anywhere.
2. **Nothing to set up for Meta.** Every company uses its own Meta app, its own Callback URL and its own
   Verify token. What one company's app sends can never reach another company.
3. **Optional: a shared Meta app.** Companies without an app of their own can use yours.
   - Put `META_APP_ID`, `META_APP_SECRET` and `META_VERIFY_TOKEN` in the server's settings. Its Callback URL
     is the CRM's address followed by `/webhooks/meta/`.
   - A company that saves its own app uses its own from then on.
   - The companies then share their pages and accounts with your Meta business, and Meta must approve your app.
4. **Test on the test server first,** with a real page, number and Instagram account. Meta
   renames its screens often; the names above may differ slightly.
