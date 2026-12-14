# Phase 7: Sales pipeline and helpdesk

Deals and tickets sit next to the inbox and the contacts from Phases 4 to 6. Both open from a
conversation in one click. Both write every change into the contact's timeline, and both update
open pages live (WebSocket events `deals.changed` and `tickets.changed`; no polling).

Both are plan features: `sales` (Deals menu, Settings → Pipelines and Products) and `helpdesk`
(Tickets menu, Settings → Helpdesk). Without the feature the menu items are hidden and the pages
answer "not part of your plan" (403). The demo plans Growth and Business include both.

## Done when

| Goal | Status | How it is checked |
|---|---|---|
| SLA timers count only business hours | Done | `tests/test_helpdesk.py`: `test_business_minutes_skip_nights_weekends_and_holidays`, `test_ticket_sla_counts_only_business_hours`, `test_waiting_for_the_customer_pauses_the_solve_clock` |
| SLA timers fire breach alerts | Done | `test_breach_alert_fires_once_with_a_warning_before` (warning 15 minutes before, one alert, `sla_breached` timeline event) |
| Stage changes appear in the timeline | Done | `tests/test_sales.py`: `test_drag_to_another_stage_is_in_the_timeline_and_pushed_live` |
| Seen in the browser | Done | Board drag and drop, deal timeline, ticket SLA card, priority change, rating page (see "Checked live" below) |

## Sales pipeline

- **Pipelines and stages** (Settings → Pipelines). The first visit to Deals creates a default
  pipeline: New 10%, Qualified 30%, Proposal sent 60%, Negotiation 80%, Won, Lost. Stages can be
  added, renamed, moved and deleted. Won and Lost always stay last. A stage or pipeline that still
  has deals cannot be deleted.
- **Board** (`/app/deals/`). One column per stage. Each column shows its count and value. Cards
  move by native drag and drop (`static/js/sales.js`); the move is a POST that returns JSON, and on
  an error the card goes back. Dropping on Lost asks for the reason first. The cards at the top
  show open deals, open value, the weighted forecast (value × stage chance) and won this month.
- **List** (`/app/deals/list/`). A DataTable with the same filters.
- **Deal page**. A stage bar (click to move), Won / Lost / Open again, details, products, notes
  and calls, and the timeline.
- **Products** (optional, Settings → Products). When a deal has product lines, its value is their
  total.
- **Who sees what**. `deals.view_all` sees every deal. Agents (`deals.view_own`) see and own only
  their own deals, and cannot give a deal to someone else.

Timeline events: `deal_created`, `deal_stage` (old → new), `deal_won`, `deal_lost` (with the
reason). They are written on the deal and on its contact.

## Helpdesk

- **Tickets** are numbered per company: `TCK-000001` (prefix in Settings → Helpdesk).
- **Fields**: category, priority (low, normal, high, urgent), status (open, pending = waiting for
  the customer, resolved, closed), team and assignee. They change on the ticket page and are
  saved at once. Every change is in the timeline.
- **Views**: Mine, Nobody's yet, All I can see. Status tabs: Open, Waiting, SLA missed, Solved,
  Any.
- **From a conversation**: "Create ticket" on the inbox side panel. The subject is the customer's
  last message and the ticket links back to the conversation. The agent's next reply in that
  conversation counts as the ticket's first response.

### SLA

An SLA policy sets two targets per priority, in minutes: the first answer and the solve time.
Default targets:

| Priority | First answer | Solved |
|---|---|---|
| Urgent | 30 min | 4 h |
| High | 1 h | 8 h |
| Normal | 4 h | 24 h |
| Low | 8 h | 48 h |

- With "business hours only" (the default), the clock counts only the company's business hours
  (Settings → Business hours: opening times per weekday and holidays, in the company's time
  zone). The default
  hours are Sunday to Thursday 10:00 to 18:00, Asia/Dhaka. The math is in `apps/companies/hours.py`.
- A category can have its own policy; otherwise the default policy is used.
- Changing the priority calculates the due times again from the ticket's start.
- While the ticket is **pending** (waiting for the customer), the solve clock is paused. When it
  opens again, the remaining business time continues.
- The `sla-check` beat job runs every minute. It warns the assignee 15 minutes before a due time
  (notification `sla_warning`). When the time is missed it alerts the assignee and the managers
  (`sla_breach`), marks the ticket and writes an `sla_breached` event. Each alert is sent once.

### Customer rating (CSAT)

When a ticket is resolved (and, if switched on, when a conversation is resolved), the customer is
asked to rate the help from 1 to 5:

- In the conversation's own channel when it can reach the customer, otherwise by email.
- At most one question per conversation in 12 hours.
- The link is public: `/r/<token>/`. Opening it never saves a rating (mail scanners open links).
  Only the form POST saves it. The rating goes onto the ticket and the timeline, and the agent
  gets a notification.
- Settings → Helpdesk: switch it on or off for tickets and for conversations, and change the
  question.

## Checked live (dev server, demo company)

- Board: dragged "Spare parts" from New to Qualified. The forecast went up by 45,000 × 20%, the
  empty column showed "Drop a deal here", and the deal's timeline showed "Spare parts: New →
  Qualified".
- Tickets on a Sunday evening, after hours: the High ticket's first answer was due Monday 11:00,
  and its solve time Monday 18:00. After changing it to Urgent: Monday 10:30 and 14:00, with
  "priority High → Urgent" in the timeline.
- Rating page: chose 4, sent a comment; the ticket shows 4.

## Files

- `apps/sales/` (models, services, views, forms, `templatetags/sales.py`), `templates/sales/`,
  `static/js/sales.js`.
- `apps/tickets/` (models, services with SLA and CSAT, tasks, views), `templates/tickets/`,
  `templates/layouts/public.html`.
- `apps/companies/hours.py`: business-hours math.
- `apps/core/public_urls.py`: public links (`public:csat`, `public:unsubscribe`).
- Tests: `tests/test_sales.py`, `tests/test_helpdesk.py`, and the new cases in
  `tests/test_isolation.py`.
