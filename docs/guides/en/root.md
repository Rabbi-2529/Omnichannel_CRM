# Guide for the platform team

This guide is for root staff: the people who run the platform for all companies. Root pages
need two-step login (an authenticator app). Every change you make is written to the audit log.

## Companies

**Companies** lists every company with its plan, status and users.

- **Create company**: the company's details, its plan, and its owner. The owner gets an email
  to set a password (or you set one and they change it at the first login).
- The company page shows users, usage against the plan's limits, subscription history,
  invoices, the data exports and the latest audit lines.
- **Edit** changes the details; **Plan** changes the plan or sets limits for this one company
  (they win over the plan).
- **Log in as this user** opens the company as one of its users, to help them. A bar at the
  top shows you are doing it, and everything is in the audit log with your name.

### Status

| Status | Meaning |
|---|---|
| Trial | Free trial until its end date. |
| Active | Paid and working. |
| Suspended | Nobody can log in (for example unpaid). Incoming messages are still stored; nothing is sent. **Activate** brings it back. |
| Expired | The plan ended after the grace days. Only people with billing access can log in, to pay. |
| Closed | Everyone is logged out. The data is kept for the days set in **Settings** (30 by default), then deleted for good, files included. **Restore** brings it back within that time. |

**Before closing a company**, make a data export (the Close dialog does it for you when its
box is ticked) and give the file to the company. The export holds contacts, conversations and
files, deals, tickets, tasks and users; never passwords, tokens or keys.

## Plans and billing

- **Plans**: price per month and year, the limits (users, channels, contacts, messages a month,
  storage) and the features (SMS, WhatsApp, campaigns, API, …).
- **Billing**: all invoices and payments. Record a bank transfer or cash payment on the invoice
  page, or cancel an invoice. On a company page **Make an invoice** allows any plan, length and
  your own price (with a note).
- **Settings → Online payment**: bKash and SSLCommerz. Keep them on sandbox until you go live.
  Secret values are stored encrypted and never shown again.

## Root staff

**Root staff** adds platform team members with a role. **Super Admin** can do everything;
**Support** can view companies and the audit log only. Make your own roles for other jobs.
Every root user must set up two-step login.

## Settings

Platform name and logo, support email and phone, the email account mails are sent from (with a
test email button), the default SMS account for reminders, online payment, the lines printed on
invoices, trial days, grace days and how long closed companies are kept.

## Audit log

Who did what, when, from which address: logins, failed logins, changes to companies, plans,
users and roles, payments, impersonation, exports and downloads. Filter by company, kind of
action and date.

## System

**System** shows the health of the platform and updates by itself.

- **Checks**: the database, Redis, the background workers of each queue (inbound, outbound,
  default), how many jobs wait in each queue, disk space, memory, the age of the last backup
  and the last restore drill.
- **Alerts**: the watch job runs every 5 minutes. When a check fails it opens an alert and tells
  everyone who may see this page (in the bell; critical ones also by email). When it works
  again the alert closes and you are told it is fixed. An open alert is not repeated.
- **Backups**: every night at 01:40 the database and all uploaded files are saved in one
  encrypted file, kept 30 days and copied off the server. **Back up now** makes one at once.
- **Restore drills**: once a month the newest backup is restored into a scratch database and
  every table is counted against it, then the scratch copy is removed. **Run a restore drill**
  does it now. A failed drill is an alert.
- **Blocked by the content policy**: scripts or frames the browser refused on our pages. A few
  from browser extensions are normal; many on one page mean something on that page is wrong.

### If something breaks

| Alert | First thing to do |
|---|---|
| Worker for "inbound" / "outbound" / "default" | Restart the Celery worker (`systemctl restart crm-worker`), then check its log. Customer messages wait in the queue meanwhile; nothing is lost. |
| Queue too long | A worker is too slow or stuck: look at the worker log; start another worker for that queue if needed. |
| Disk space | Remove old logs, check `BACKUP_DIR`; then add disk. |
| Last backup | Read the error on the Backups card. Usually the database password, the disk, or `pg_dump` missing. |
| Off-site copy | Check the upload command and its credentials (`BACKUP_UPLOAD_COMMAND`). |
| Database / Redis | Restart the service; the site shows errors until it is back. |

The full restore steps (for a real disaster) are in `docs/LAUNCH.md`.

## Companies' channels

WhatsApp, Messenger and Instagram of every company run through the platform's one Meta app. You
set it up once, and then connect each company's page or number after they share it with the
platform's business. Website chat and Telegram need only the CRM's public https:// address. The
steps are in the guide **Connecting channels**, under "For the platform team".

## The pilot and the fix list

Before launch, 2–3 real companies use the CRM for at least two weeks.

- **Pilot → Add a pilot company**: the company and the start date.
- Their users report problems with **Report a problem** (in their menu). Each report has a kind
  (bug, idea, question) and, for bugs, how bad it is. **"I cannot do my work"** is a *blocking*
  bug: you get a notification and an email at once.
- **Fix list**: every report, newest first. Open one, set the status (**Being fixed**,
  **Fixed**, **Closed, no change**) and write an answer: the reporter is told and sees it in
  **My reports**.
- **The clock**: a pilot passes after 14 days of real work (messages are being sent) with no
  blocking bug. An open blocking report stops the clock; when you mark it **Fixed** the count
  starts again from that moment.
- **Launch checklist** (on the Pilot page): enough pilots passed, no blocking report open, a
  restore drill passed in the last 35 days, the last backup copied off the server, no critical
  alert. When all are green: ready to launch.
