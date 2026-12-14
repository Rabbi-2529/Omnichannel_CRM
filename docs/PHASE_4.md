# Phase 4: Contacts and CRM base

One record per customer, with their company (account), tags, extra fields, tasks and a timeline
of everything that happened. Lists are server-side DataTables (paging, sorting and search in the
database), every picker is a Select2 box (contacts and accounts are searched on the server as you
type), and every page updates by itself when a colleague changes something.

## Done when

| Goal | How it is checked |
|---|---|
| 50,000 contacts import in the background with no timeout | Timed on the dev database (below) and `tests/test_crm.py::test_import_runs_many_rows_in_batches` |
| Duplicates by phone/email are found | `test_duplicates_are_found_by_phone_and_email`, `test_import_guesses_columns_and_skips_duplicates`, `test_import_create_rule_keeps_duplicates`, the Duplicates page |
| No company sees another's contacts, accounts, tasks, imports, tags or fields | `tests/test_isolation.py` (a case for every URL with an id), `test_lookups_only_show_my_company`, `test_bulk_tag_owner_and_stage` |

**The 50,000-row run** (dev machine, Windows, one Celery worker with `-P solo`, PostgreSQL in
Docker): a 3.7 MB CSV with 500 repeated mobile numbers and 200 broken ones. Upload, column
guess and "Start the import" answer at once; the worker took **75 seconds**: 49,301 added,
494 skipped as duplicates, 205 not imported (broken numbers, listed in the error file). The
progress page counted up live the whole time and switched to "Finished" by itself. Afterwards the
contact list answered in about 0.2 to 0.4 seconds for a page, a search or a sort over the 49,301
contacts.

## Pages (`/app/`)

| Page | Permission | What it does |
|---|---|---|
| Contacts | `contacts.view` | Stage tabs with counts; search (name, any form of the mobile number, email); owner, tag, account, source and date filters; saved views (mine or shared); tick rows (kept across pages, or "select all N that match") for bulk tag / untag / owner / stage / delete |
| Contact page | `contacts.view` | Details, tags, custom fields, channel identities; note / call / meeting composer; timeline and tasks tabs |
| New / edit contact | `contacts.create`, `contacts.edit` | Mobile numbers are stored as E.164 (`01711…` → `+8801711…`, from the company's default country). Saving a possible duplicate warns and links to Duplicates |
| Delete | `contacts.delete` | Soft delete: the contact leaves every list, its history is kept |
| Export | `contacts.export` | CSV or Excel of what the filters show; audited (`contacts.exported` with the count and filters); cells that look like formulas are written as text |
| Import | `contacts.import` | See below |
| Duplicates / Merge | `contacts.merge` | Groups of contacts sharing a mobile number or email. Merge keeps the chosen contact and moves the others' identities, tasks, timeline and tags to it, fills its empty details, and removes the others (audited) |
| Accounts | `contacts.view` (create/edit/delete as contacts) | Table, account page with its contacts, tasks and a timeline of the account and its contacts. Deleting an account keeps its contacts |
| Tasks | `tasks.manage` | Mine / given by me / nobody's / everyone's (the last two need `tasks.view_all`); open, due today, overdue, done; tick done from the list. Due time, reminder time, priority, contact or account |
| Settings → Tags | `settings.tags` | Name and color (used in lists, filters, bulk actions and imports) |
| Settings → Custom fields | `settings.fields` | For contacts or accounts: text, long text, number, date, one of a list, yes/no, web address; required or not; order. The key is used in imports and fixed after creation |

### Import

1. **Upload** a CSV (any common encoding and separator) or an Excel `.xlsx`, up to 20 MB and
   200,000 rows. The first row holds the column names.
2. **Match columns.** Columns are guessed from their names (Name, First/Last name, Phone, Mobile,
   WhatsApp, Email, Company, Tags, Notes, Stage, Owner email, Language, custom field keys…); each can
   be changed or skipped. Choose what happens when the mobile number or email is already a contact:
   **skip** the row, **update** the contact (fills and overwrites the given details), or **create**
   it anyway (it then shows on Duplicates). Optional tags, owner and stage for every row.
3. **Import.** The file is read by the Celery worker (queue `imports`) in batches of 1,000 rows
   with bulk inserts, so no web request ever waits for it. Progress is pushed to the person who
   started it (`crm.import.progress`), and the page switches to "Finished" when done. Rows that
   could not be imported (bad mobile number or email, no name/mobile/email, a custom field value
   of the wrong kind, plan limit reached) come back as a CSV with the reason. Duplicates are also found inside the file itself.

The upload and the error file are kept in **private storage** (`PRIVATE_MEDIA_ROOT`, default
`private_media/`): they are only handed out by the app after a permission check. **Never serve
that folder from Nginx or any web server.**

### Tasks and reminders

- Giving someone a task rings their bell and, if they want it (My profile → Notifications),
  emails them. A task on a contact or account writes "Task added / done / opened again" on its
  timeline.
- The Celery beat job `task-reminders` runs every minute and sends each due reminder once (bell,
  plus email if wanted). Two workers cannot send the same reminder twice.

### Real time

| Event | Sent to | Refreshes |
|---|---|---|
| `crm.contacts.changed` | company | contact list, stage counts, a contact's info card (only that contact's page, via `data-rt-match`), duplicates, tags |
| `crm.timeline.changed` | company | the timeline and task list on that contact's or account's page |
| `crm.accounts.changed` | company | account list, that account's page |
| `crm.tasks.changed` | company | task list and counts, "My tasks" on the dashboard |
| `crm.import.progress`, `crm.import.finished` | the person who started the import | the progress page |

`data-rt-match="<id>"` on a live region (new in `static/js/app.js`) makes it reload only when the
event is about that record (`data.id` or `data.ids`).

### Select2 and DataTables additions

- `<select data-ajax-url="…">`: Select2 searches the server as you type (`{results: [{id, text}],
  pagination: {more}}`), used for contacts and accounts so a form never loads 50,000 options.
- Server-side table cells are treated as text (a `+880…` number is not sorted or aligned as a
  number). Filter forms skip the CSRF token and fields marked `data-no-filter`.
- `static/js/crm.js`: row ticks and the bulk bar (`<table data-selectable>`,
  `<form class="bulk-bar">`), export links and saved views that carry the filters on screen, the
  live import progress, and ticking a task done without leaving the list.

## Files

- `apps/crm/`: `models.py`, `services.py`, `imports.py`, `exports.py`, `forms.py`, `views.py` (contacts, bulk, export, merge, timeline, saved views), `other_views.py` (accounts, tasks, imports, tags and fields settings), `tasks.py` (Celery), `templatetags/crm.py`, `urls.py`, migrations `0001`, `0002`
- `templates/crm/…`, `templates/emails/task.*`
- `static/js/crm.js`, additions in `static/js/ui.js`, `static/js/app.js`, `static/css/app.css`
- `tests/test_crm.py`, new cases in `tests/test_isolation.py`

## Next: Phase 5

The unified inbox: live website chat, SMS and email in one place; messages create and link
contacts by their channel identity. Built: see [PHASE_5.md](PHASE_5.md).
