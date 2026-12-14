# Phase 3: Company admin (users, roles, teams)

Phase 3 lets a company run itself: its profile and business hours, its people, what each role may
do, and teams. Every page updates by itself when a colleague changes something (WebSocket push,
no polling). All settings pages live under **Settings** (`/app/settings/`), which opens the first
section the user may see.

## Done when

| Goal | How it is checked |
|---|---|
| The owner creates a manager and an agent | `tests/test_company_admin.py::test_owner_creates_a_manager_and_an_agent` |
| The agent sees only allowed menus and pages (per role) | `test_menus_follow_the_role`, `test_pages_follow_the_role` (agent, manager and admin on 15 pages) |
| An extra user beyond the plan limit is refused | `test_user_beyond_the_plan_limit_is_refused`, `test_reactivating_a_user_beyond_the_plan_limit_is_refused` |
| No company sees another's users, roles or teams | `tests/test_isolation.py` (a case for every URL with an id) |

## Pages (`/app/settings/`)

| Page | Permission | What it does |
|---|---|---|
| Company profile | `settings.company` | Name, logo, contact details, timezone, language, default country code (for phone numbers typed without one), "everyone must use two-factor login". The owner can **transfer ownership** here (asks for their password; they become an Admin) |
| Business hours | `settings.company` | Opening time per weekday (in the company's timezone) and holidays (closed all day). Used by away messages and SLA times from phase 5 |
| Users | `settings.users` | Table with status tabs (all, invited, active, inactive), role and team filters, search, and the seat bar (`used / plan limit`) |
| Add / edit user | `settings.users` | Name, email (login, fixed after creation), mobile, role, teams, max open chats. Access: invite link (recommended) or a password set now (changed at first login). On the edit page: send a new invite or reset link, deactivate (with hand-over), activate |
| Roles | `settings.roles` | System roles (Owner, Admin, Manager, Agent) and custom roles, with how many people have each. **Copy** makes an editable version of any role |
| Role form | `settings.roles` | The permission grid: one box per group with "all of this group", a live count. Boxes for permissions the editor does not have are disabled |
| Teams | `settings.teams` | Name, lead (always a member), members, auto-assign (used from phase 5) |
| Tags, Custom fields | `settings.tags`, `settings.fields` | See [PHASE_4.md](PHASE_4.md) |

My profile (`/account/profile/`) gains **Notifications**: a sound, a desktop pop-up, an email when
someone gives me a task, an email for task reminders. A change reaches every open tab of the user
at once.

## Rules that keep it safe

- **Seats.** Invited and active users take a seat; deactivated users do not. Adding or
  reactivating a user locks the company row, counts, and refuses beyond `company.limit("max_users")`.
- **No climbing.** Nobody but the owner may give a role that holds a permission they do not have
  themselves, or create/edit a role with such permissions. Nobody changes their own role, the
  Owner role, or a role ranked above their own. Only the owner transfers the company.
- **Nobody locks the door behind them.** The owner and yourself cannot be deactivated; a system
  role or a role with people in it cannot be deleted.
- **Hand-over.** Deactivating a user moves their open tasks, the contacts and accounts they own
  to the person chosen (or leaves them unassigned), logs them out everywhere and writes it to the
  audit log (`user.work_reassigned`).
- A role change logs the user's sessions out of stale permissions: open pages re-check at once.

## How the pieces fit

- `apps/company_admin/services.py` does the work (`add_user`, `update_user`,
  `deactivate_company_user`, `activate_company_user`, `send_access_email`, `transfer_ownership`,
  `create_role`, `update_role`, `delete_role`, `save_team`, `delete_team`). Views check
  permissions and forms only. Every change is audited and pushed: `company.users.changed`,
  `company.roles.changed`, `company.teams.changed` (and `root.companies.changed` for the root panel).
- `apps/rbac/services.py`: `can_assign_role` (rank and permission subset), `can_edit_role`.
- New permission `tasks.view_all` ("See and change everyone's tasks"), given to Owner, Admin and
  Manager by the data migration `crm/0002_tasks_view_all`.
- The Settings menu item shows for anyone with any settings permission (`MenuItem.perm` may now be
  a tuple: any one of them).

## Files

- `apps/company_admin/`: `views.py` (settings menu, profile, hours, transfer), `users.py`, `roles.py` (roles and teams), `forms.py`, `services.py`, `urls.py`
- `apps/accounts/`: `NotificationPrefsForm`, `User.notification_prefs` (migration `0004`), view `notification_prefs`
- `templates/company_admin/…`, the Notifications card in `templates/accounts/profile.html`
- `tests/test_company_admin.py`, new cases in `tests/test_isolation.py`

## Next

[Phase 4](PHASE_4.md): contacts, accounts, tasks and the timeline.
