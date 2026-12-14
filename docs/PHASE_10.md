# Phase 10: Billing and subscriptions

Plan limits are enforced everywhere, each company sees its usage, pays its invoices online (bKash or
SSLCommerz) or by bank transfer recorded by root, gets reminders before its plan ends, keeps working
for some grace days, and is shut out (except the billing page) when it does not pay. A successful
payment brings it back at once, without anyone at the platform doing anything.

> **Honest status.** Everything below is covered by tests, and the whole "expired → pay → back"
> path was clicked through in the browser. **No real gateway was used.** bKash and SSLCommerz are
> tested only against fakes built from their public API documents (tests), and against a local
> bKash stand-in (live check). Before taking real money, run one payment on each gateway's own
> sandbox with real sandbox merchant accounts, then switch "Sandbox" off. The PDF file needs
> WeasyPrint (Linux with Pango), as in Phase 9; without it "PDF" opens a print-ready page.

## Done when

| Goal | Status | How it is checked |
|---|---|---|
| An expired company sees only the billing page | Done | `tests/test_billing.py::test_expired_company_sees_only_billing_and_a_bkash_payment_brings_it_back`: inbox, dashboard and settings all redirect to billing; the menu has only Billing; agents are refused |
| A successful payment reactivates it by itself | Done | Same test: invoice → bKash → callback → company active, new paid period, everyone can work, receipt email. SSLCommerz: `test_sslcommerz_ipn_reactivates_and_the_browser_return_does_not_pay_twice`. Root's bank transfer: `test_root_records_a_bank_transfer_and_the_company_comes_back` |
| A forged or wrong payment does not | Done | `test_a_forged_or_unpaid_bkash_return_changes_nothing`, `test_a_bkash_answer_with_another_amount_is_refused`, `test_sslcommerz_forged_ipn_and_risky_payments_do_not_reactivate` |
| Seen in the browser | Done | See "Checked live" |

## Plan limits

| Limit | What counts | When full |
|---|---|---|
| Users | Active and invited users | No new invite or reactivation |
| Channels | Channels not turned off | No new channel |
| Contacts | Contacts of the company | No new contact; imports stop at the limit |
| Messages a month | Messages the company **sends**: agent replies, bot / welcome / away / automation messages, campaign messages, on every channel. Notes are not counted. Customer messages are free and never blocked | Replies are refused with the "used up" text; automatic messages are skipped quietly; a campaign cannot start without enough left and pauses when the month runs out |
| Storage | Size of the files in conversations | Agents cannot attach more; files from customers are always kept |
| Features | The plan's feature flags (SMS, WhatsApp, campaigns…) | A channel outside the plan stops sending; its incoming messages still arrive |

Every refusal ends with "Upgrade your plan in Settings → Billing to get more." Root's own limits for
a company (Phase 2) still win over the plan.

How the monthly count works: one row per company and month (`UsageCounter`, the company's own time
zone) is raised with a single conditional `UPDATE … WHERE value <= limit - n`, so two agents at the
same moment can never go past the limit. A message the provider refuses at once is given back; one
that fails later still counts (it was sent). The first time a month's row is made it starts from the
messages already in the tables, so the count is right from the first day after this update.

**Smaller plans** never delete anything: the price box lists what is over the new plan's limits
("you have 4 users, Lite allows 1…"), and adding more stays blocked until the company is under.

## Invoices and prices (`/app/settings/billing/`, permission `settings.billing`, Owner)

- The company chooses a plan and 1, 3, 6 or 12 months; 12 months use the plan's yearly price when it
  has one. The price box updates as they choose (HTMX).
- **Renewal** (same plan, still paid): the new period starts the second the current one ends.
- **Plan change**: starts when paid. The unused part of what was paid (time left × price paid) is
  taken off. Credit beyond the new price becomes extra days on the new plan; an invoice of ৳0 is
  confirmed with one click. A period paid in advance is cancelled and counted in the credit.
- **New** (after a trial or after expiry): starts when paid.
- One open invoice per company: a new one cancels the older unpaid one. Numbers are
  `INV-<year>-<00001>`, counted under a row lock so they never repeat.
- The company can cancel its own unpaid invoice (not while an online payment is going on).
- Invoice page, printable page and PDF (WeasyPrint where installed). Root's "Invoices come from"
  lines (name, address, BIN) are printed at the top.

## Online payment

Root turns each gateway on in **Root → Settings → Online payment** (sandbox by default). Secrets
are stored encrypted, never shown again, and a blank field keeps the saved value.

**The rule: nothing a browser or callback says is believed.** A payment is looked up by our own
reference and then confirmed by the gateway's API, for that reference and the exact amount:

- **bKash** (tokenized checkout v1.2.0-beta): grant token → create (our reference as
  `merchantInvoiceNumber`) → payer pays on bKash → `/webhooks/payments/bkash/` → we call
  **execute**, and if needed **payment/status**. Only `transactionStatus = Completed` with the same
  amount and reference counts. Tokens are never stored.
- **SSLCommerz** (v4): session → payer pays → browser return (`/webhooks/payments/sslcommerz/return/`)
  and server IPN (`/webhooks/payments/sslcommerz/`) → we call the **validation API** with the
  `val_id`. Only `VALID` / `VALIDATED` with our `tran_id`, BDT and the same amount counts.
  `risk_level = 1` stays pending for a person to check.
- A success always wins over an earlier "cancel" or "fail" (the money was taken). The invoice is
  applied once, under a row lock; if money arrives twice for one invoice both payments are kept,
  the audit log says "paid twice" and root staff get a notification to refund one.
- Every 5 minutes a job asks the gateway about payments still waiting (payer paid but never came
  back). One still unfinished after a day is closed as failed.
- No gateway set up: the invoice says to pay by transfer and tell support; root records it.

## Root (`/root/billing/`, permission `root.billing.manage`, Super Admin)

- Tiles (to pay, received this month, online payments waiting, companies in grace days), all
  invoices with a status filter, latest payments. The page updates live.
- Invoice page: **Record a payment** (bank transfer, cash, cheque, bKash/Nagad send money, other;
  the full invoice amount; reference and note), **Cancel the invoice** (reason in the audit log).
- Company page: invoices card and **Make an invoice**: any plan, 1–24 months, an own price (needs a
  note, printed on the invoice). Its usage numbers are now the enforced ones (messages sent this
  month, real storage).
- The Support role cannot open any billing page.

## Reminders, grace days, expiry

- 7, 3 and 1 days before a trial or paid plan ends (from 09:00 company time, once each): email to
  the owner and everyone with billing access, plus an SMS to the owner through the platform's own
  SMS account (Root → Settings → Default SMS API; none set = email only). A paid plan's first
  reminder makes the renewal invoice, so the email links straight to it.
- The day a paid period ends with nothing after it: marked past due, "grace days" email. The team
  keeps working for the grace days (Root → Settings, default 7, kept on each period).
- After the grace days: the company becomes Expired (Phase 2 job), with an "expired" email. Only
  users with billing access can log in, and they see only the billing page.
- A banner on every page for billing users: plan or trial ending within 7 days, grace days, and
  messages at 90 % or used up.

## Checked live (dev server, 14 Dec 2026)

With a throwaway company "Billing Check Ltd" (Starter, ended 29 Nov) and a local bKash stand-in
(`BKASH_SANDBOX_URL=http://127.0.0.1:8779/v1.2.0-beta`; no real gateway, no money):

1. Root → Settings → Online payment: bKash turned on with made-up sandbox values; the name and
   switches sit on one line; secrets are not shown back after saving.
2. While still in its grace days the owner saw "Your plan ended on 29 Nov 2026. Renew by
   6 Dec 2026…" with **Renew now**.
3. Expired: opening the inbox landed on Billing; the menu had only Billing; usage meters shown.
4. Growth + 3 months: the price box showed ৳13,500 at once; **Make the invoice** → INV-2026-00001.
5. **Pay ৳13,500 with bKash** → stand-in page → Confirm → back on the invoice: "Payment received.
   Thank you! Your plan is paid until 13 Mar 2027." The full menu came back with Growth's modules.
6. Printable invoice: seller lines, period, "Paid on 14 December 2026 with bKash", transaction id.
7. Root → Billing: received ৳13,500, the invoice paid, the payment with its bKash transaction id.

## Settings (`.env`)

```
BKASH_SANDBOX_URL=https://tokenized.sandbox.bka.sh/v1.2.0-beta
BKASH_LIVE_URL=https://tokenized.pay.bka.sh/v1.2.0-beta
SSLCOMMERZ_SANDBOX_URL=https://sandbox.sslcommerz.com
SSLCOMMERZ_LIVE_URL=https://securepay.sslcommerz.com
```

The defaults are the gateways' public addresses; change them only for a local stand-in. `SITE_URL`
must be the public address of the CRM: the gateways send payers and IPNs back to it.

## Files

- `apps/billing/`: models (usage counter, invoices and their number counter, payments, sent
  reminders), `limits.py` (counting and checks), `services.py` (prices, invoices, applying a paid
  invoice), `gateways/` (bKash, SSLCommerz), `webhooks.py`, `views.py`, `jobs.py` + `tasks.py`
  (hourly reminders and past due, 5-minute payment check), `notices.py` (emails and SMS),
  `pdf.py`, `context_processors.py` (the banner), `forms.py`, `templatetags/billing.py`
- `apps/root/billing.py`, root URLs and `templates/root/billing/`
- Limits wired into `apps/inbox/services.py`, `apps/campaigns/services.py`,
  `apps/company_admin/services.py`, `apps/channels/services.py`, `apps/crm/services.py`
- `apps/core/middleware.py` (expired → billing only), `apps/core/menus.py`, settings menu, root
  Settings form, `apps/core/models.py` (gateway settings, grace days, invoice header)
- Templates: `templates/billing/`, `templates/emails/billing*`; styles in `static/css/app.css`
  and `static/css/invoice-print.css`
- Tests: `tests/test_billing.py` (33), billing cases in `tests/test_isolation.py`
