"""Every permission code in the system, and the default roles.

The database table rbac_permission is filled from this file by `manage.py sync_permissions`
(it also runs after every `migrate`). Add a new code here, never only in the database.
"""

from dataclasses import dataclass

from django.utils.translation import gettext_lazy as _

ROOT = "root"
COMPANY = "company"


@dataclass(frozen=True)
class PermDef:
    code: str
    label: str
    group: str
    level: str


ROOT_PERMISSIONS = [
    PermDef("root.dashboard", _("View the root dashboard"), _("Dashboard"), ROOT),
    PermDef("root.companies.view", _("View companies"), _("Companies"), ROOT),
    PermDef("root.companies.create", _("Create companies"), _("Companies"), ROOT),
    PermDef("root.companies.edit", _("Edit companies, plans and limits of a company"), _("Companies"), ROOT),
    PermDef("root.companies.suspend", _("Suspend and activate companies"), _("Companies"), ROOT),
    PermDef("root.companies.close", _("Close and restore companies"), _("Companies"), ROOT),
    PermDef("root.companies.login_as", _("Log in as a company user"), _("Companies"), ROOT),
    PermDef("root.plans.manage", _("Manage plans"), _("Plans and billing"), ROOT),
    PermDef("root.billing.manage", _("Manage invoices and payments"), _("Plans and billing"), ROOT),
    PermDef("root.staff.manage", _("Manage root staff and root roles"), _("System"), ROOT),
    PermDef("root.settings.manage", _("Manage global settings"), _("System"), ROOT),
    PermDef("root.audit.view", _("View the audit log"), _("System"), ROOT),
    PermDef("root.system.view", _("View system health"), _("System"), ROOT),
    PermDef("root.system.manage", _("Start backups and restore drills"), _("System"), ROOT),
    PermDef("root.feedback.manage", _("Read and answer problem reports (the fix list)"), _("System"), ROOT),
    PermDef("root.reports.view", _("View platform reports (usage and revenue)"), _("Dashboard"), ROOT),
]

COMPANY_PERMISSIONS = [
    PermDef("dashboard.view", _("View the dashboard"), _("Dashboard"), COMPANY),
    PermDef(
        "inbox.view_assigned", _("See own and unassigned conversations of own teams"), _("Inbox"), COMPANY
    ),
    PermDef("inbox.view_team", _("See all conversations of own teams"), _("Inbox"), COMPANY),
    PermDef("inbox.view_all", _("See all conversations"), _("Inbox"), COMPANY),
    PermDef("inbox.reply", _("Reply to conversations"), _("Inbox"), COMPANY),
    PermDef("inbox.assign", _("Assign and transfer conversations to others"), _("Inbox"), COMPANY),
    PermDef("contacts.view", _("View contacts"), _("Contacts"), COMPANY),
    PermDef("contacts.create", _("Create contacts"), _("Contacts"), COMPANY),
    PermDef("contacts.edit", _("Edit contacts"), _("Contacts"), COMPANY),
    PermDef("contacts.delete", _("Delete contacts"), _("Contacts"), COMPANY),
    PermDef("contacts.merge", _("Merge duplicate contacts"), _("Contacts"), COMPANY),
    PermDef("contacts.import", _("Import contacts"), _("Contacts"), COMPANY),
    PermDef("contacts.export", _("Export contacts"), _("Contacts"), COMPANY),
    PermDef("deals.view_own", _("See own deals"), _("Sales"), COMPANY),
    PermDef("deals.view_all", _("See all deals"), _("Sales"), COMPANY),
    PermDef("tickets.view_own", _("See own tickets"), _("Helpdesk"), COMPANY),
    PermDef("tickets.view_all", _("See all tickets"), _("Helpdesk"), COMPANY),
    PermDef("tasks.manage", _("Create and manage tasks"), _("Tasks"), COMPANY),
    PermDef("tasks.view_all", _("See and change everyone's tasks"), _("Tasks"), COMPANY),
    PermDef("campaigns.create", _("Create campaigns"), _("Campaigns"), COMPANY),
    PermDef("campaigns.send", _("Send campaigns"), _("Campaigns"), COMPANY),
    PermDef("automation.manage", _("Manage automation rules"), _("Automation"), COMPANY),
    PermDef("reports.view_own", _("See own reports"), _("Reports"), COMPANY),
    PermDef("reports.view_all", _("See all reports"), _("Reports"), COMPANY),
    PermDef("reports.export", _("Export reports"), _("Reports"), COMPANY),
    PermDef("settings.users", _("Manage users"), _("Settings"), COMPANY),
    PermDef("settings.roles", _("Manage roles"), _("Settings"), COMPANY),
    PermDef("settings.teams", _("Manage teams"), _("Settings"), COMPANY),
    PermDef("settings.channels", _("Manage channels"), _("Settings"), COMPANY),
    PermDef("settings.company", _("Manage company profile and settings"), _("Settings"), COMPANY),
    PermDef("settings.api", _("Manage API keys and webhooks"), _("Settings"), COMPANY),
    PermDef("settings.canned", _("Manage canned replies"), _("Settings"), COMPANY),
    PermDef("settings.tags", _("Manage tags"), _("Settings"), COMPANY),
    PermDef("settings.fields", _("Manage custom fields"), _("Settings"), COMPANY),
    PermDef("settings.sales", _("Manage pipelines, deal stages and products"), _("Settings"), COMPANY),
    PermDef(
        "settings.helpdesk",
        _("Manage ticket categories, SLA and satisfaction surveys"),
        _("Settings"),
        COMPANY,
    ),
    PermDef("settings.billing", _("Manage subscription and billing"), _("Settings"), COMPANY),
    PermDef("company.transfer_ownership", _("Transfer company ownership"), _("Settings"), COMPANY),
    PermDef("company.export_data", _("Download all of the company's data"), _("Settings"), COMPANY),
]

ALL_PERMISSIONS = ROOT_PERMISSIONS + COMPANY_PERMISSIONS
PERMISSIONS_BY_CODE = {p.code: p for p in ALL_PERMISSIONS}
ROOT_CODES = frozenset(p.code for p in ROOT_PERMISSIONS)
COMPANY_CODES = frozenset(p.code for p in COMPANY_PERMISSIONS)

_ADMIN_EXCLUDED = {"settings.billing", "company.transfer_ownership", "company.export_data"}
_MANAGER = {
    "dashboard.view",
    "inbox.view_assigned",
    "inbox.view_team",
    "inbox.view_all",
    "inbox.reply",
    "inbox.assign",
    "contacts.view",
    "contacts.create",
    "contacts.edit",
    "contacts.delete",
    "contacts.merge",
    "contacts.import",
    "contacts.export",
    "deals.view_own",
    "deals.view_all",
    "tickets.view_own",
    "tickets.view_all",
    "tasks.manage",
    "tasks.view_all",
    "campaigns.create",
    "campaigns.send",
    "reports.view_own",
    "reports.view_all",
    "reports.export",
    "settings.canned",
    "settings.tags",
    "settings.fields",
    "settings.sales",
    "settings.helpdesk",
}
_AGENT = {
    "dashboard.view",
    "inbox.view_assigned",
    "inbox.reply",
    "contacts.view",
    "contacts.create",
    "contacts.edit",
    "deals.view_own",
    "tickets.view_own",
    "tasks.manage",
    "reports.view_own",
}

# key -> (name, permission codes). Created for every new company; Owner always has every company code.
DEFAULT_COMPANY_ROLES = {
    "owner": ("Owner", COMPANY_CODES),
    "admin": ("Admin", COMPANY_CODES - _ADMIN_EXCLUDED),
    "manager": ("Manager", frozenset(_MANAGER)),
    "agent": ("Agent", frozenset(_AGENT)),
}

# Root roles. Super Admin always has every root code.
DEFAULT_ROOT_ROLES = {
    "super_admin": ("Super Admin", ROOT_CODES),
    "support": ("Support", frozenset({"root.dashboard", "root.companies.view", "root.audit.view"})),
}

# Default role names are stored in English (they are data a company may rename); while a
# system role keeps its default name it is shown in the user's language (Role.display_name).
ROLE_LABELS = {
    "owner": _("Owner"),
    "admin": _("Admin"),
    "manager": _("Manager"),
    "agent": _("Agent"),
    "super_admin": _("Super Admin"),
    "support": _("Support"),
}
DEFAULT_ROLE_NAMES = {
    key: name for key, (name, _codes) in (DEFAULT_COMPANY_ROLES | DEFAULT_ROOT_ROLES).items()
}

# Order of power, used to stop users giving a role higher than their own.
COMPANY_ROLE_RANK = {"owner": 4, "admin": 3, "manager": 2, "agent": 1}
