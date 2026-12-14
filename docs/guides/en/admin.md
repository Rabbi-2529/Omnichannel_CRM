# Guide for company admins

This guide is for the owner of a company account and the people who set it up: users, roles,
channels, the inbox rules, automation, campaigns, billing and your data. Everything here is
under **Settings** in the menu (each page shows only if your role may use it).

## Setting up, step by step

1. **Company profile**: name, logo, time zone, language and your colours.
2. **Business hours**: opening times and holidays. They decide when the away message is sent
   and how ticket time limits (SLA) are counted.
3. **Channels**: connect what your customers use (see below).
4. **Teams**: for example "Sales" and "Support".
5. **Users**: invite your people and give each a role and teams.
6. **Inbox**: how new conversations are shared out.
7. **Canned replies**: the answers you type most often.

## Users, roles and teams

- **Users → Add**: name, email, role and teams. They get an email to choose their password.
  Your plan decides how many users you can have.
- **Deactivate** a user who leaves: they are logged out at once and cannot log in any more;
  their conversations and history stay.
- **Roles** decide what someone may do. There are four ready ones:

| Role | Can do |
|---|---|
| Owner | Everything, including billing and giving the company to someone else. There is always one owner. |
| Admin | Everything except billing, transferring the ownership and downloading all data. |
| Manager | The team's work: all conversations of their teams, reports, assigning. |
| Agent | Their own and the unassigned conversations of their teams. |

You can make your own roles (**Roles → New role**) and tick exactly what they may do. Nobody
can give a role higher than their own.

- **Teams** group people. A conversation or ticket can belong to a team; people then see the
  work of their teams.

## Channels

**Settings → Channels** connects the places your customers write from. Each channel shows its
state; **Check now** tests it again.

| Channel | What you need |
|---|---|
| Website chat | Copy the code into your website (before `</body>`). Choose its colour, greeting, the questions asked before the chat, and the websites it may run on. |
| SMS | Your SMS API key and sender ID. SMS is for sending: customers' replies do not come into the inbox yet. |
| Email | The mailbox's IMAP (receiving) and SMTP (sending) details. |
| WhatsApp, Messenger, Instagram | Connect your Meta business account. WhatsApp also needs approved message templates. |
| Telegram | A bot token from @BotFather. |

The rules and the steps for each channel are in the guide **Connecting channels** (Help).

A channel can be turned off for a while. A channel with conversations cannot be removed (turn
it off instead), so history is never lost.

## The inbox

**Settings → Inbox**:

- **Who gets new conversations**: by hand, **round-robin** (each online person in turn) or
  **least busy** (the one with the fewest open chats). Only people who are online get one, and
  each person's maximum of open chats is respected.
- **Unassigned alert**: tell the managers when a conversation waits too long for someone.
- **Away message**: sent outside business hours.
- **Resolve quiet conversations**: close conversations nobody wrote in for some hours.

**Canned replies** are saved answers. Agents type **/** to use them. `{name}`,
`{first_name}` and `{agent}` are filled in.

## Sales and helpdesk

- **Pipelines**: the stages of your sales (for example New → Offer sent → Won), each with a
  chance in %. **Products** are what deals are made of.
- **Helpdesk**: ticket categories, time limits (SLA) per priority (first answer and solution,
  in business hours or around the clock), and the satisfaction question sent when a ticket is
  solved.
- **Tags** and **Custom fields** add your own labels and details to contacts.

## Automation

A rule says **when** something happens, **if** some conditions are true, **then** do something.

- **When**: a customer sends a message, a new conversation starts, a conversation is quiet for
  a while, a ticket is created, a deal moves to another stage, a contact is added.
- **If**: the text of the message, the channel, inside or outside business hours, the team,
  a contact tag, a deal value, and more.
- **Then**: assign, send to a team, tag, reply, set the priority, create a ticket, resolve,
  notify someone, or call a webhook.

Examples: send every message with "price" or "দাম" to the Sales team; make an urgent ticket
when a customer writes "complaint"; welcome new website visitors.

**Menu bot**: "Press 1 for sales, 2 for support" for new conversations; the answer sends the
conversation to that team. **Automation → Last runs** shows what each rule did.

## Campaigns

Send one message to many contacts by SMS, email or WhatsApp (an approved template).

1. **New campaign**: choose the channel, the audience (everyone, a saved contact view or a tag)
   and write the text. `{name}`, `{first_name}` and `{company}` are filled in.
2. The **preview** shows the message and how many will really get it.
3. **Test send** to your own number or email.
4. **Send now** or **schedule** it. You can pause, resume or cancel it.

People who said no are always skipped: they replied **STOP** (or বন্ধ), used the unsubscribe
link in an email, or were stopped by hand on their contact page. The report shows sent,
delivered, failed, skipped (and why) and replies.

## Reports

**Reports** show the inbox (conversations, first reply time, resolution time), the agents, the
channels, sales and tickets for the period you choose. Export them to Excel or print them.

## Billing

**Settings → Billing** (owner): your plan, what you used this month (users, channels,
contacts, messages sent, storage) and your invoices.

- Choose a plan and 1, 3, 6 or 12 months; the price box shows exactly what you pay, with the
  unused part of your current plan taken off.
- Pay online by bKash or card, or by bank transfer (then tell the platform team).
- You are reminded 7, 3 and 1 days before your plan ends. After the end you have some grace
  days; then only the owner can log in, to pay.
- Messages your customers send are always free and never blocked. Only messages you send count
  toward the monthly number.

## API and webhooks

On plans with the API, **Settings → API keys** gives your own programs access (a key is shown
once; keep it secret), and **Settings → Webhooks** tells your systems the moment something
happens. Your developers find everything in **Help → API documentation**.

## Your data

**Settings → Your data** (owner) makes one zip file with everything your company has here:
contacts, accounts, conversations and messages with their files, deals, tickets, tasks and
users. CSV files open in Excel (Bangla shows correctly). Passwords, channel tokens and API keys
are never included. The file is kept for 7 days.

If your company ever closes its account, the data is kept for 30 days and then deleted for
good, so download it first.

## Security tips

- Every user has their own login. Never share one account.
- Deactivate users who leave on their last day.
- Give people the smallest role that lets them do their work.
- Sign-ins, changes and data downloads are recorded in the platform's audit log; ask the
  platform team if you need to know who did what.
- Report anything strange with **Report a problem** in your menu.
