"""Side menus of the root panel and the company panel.

An item is shown only when:
  - the user has its permission code, and
  - its page exists (the URL name resolves). Modules built in later phases appear by themselves
    as soon as their URLs are added.
"""

from dataclasses import dataclass

from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext_lazy as _


@dataclass(frozen=True)
class MenuItem:
    label: str
    url_name: str
    icon: str
    perm: str | tuple[str, ...] | None = None  # a tuple = any one of them
    exact: bool = False  # active only on this exact URL (dashboards)
    feature: str = ""  # shown only when the company's plan has this feature


# Any one of these opens the company Settings menu (each settings page checks its own).
COMPANY_SETTINGS_PERMS = (
    "settings.company",
    "settings.users",
    "settings.roles",
    "settings.teams",
    "settings.tags",
    "settings.fields",
    "settings.channels",
    "settings.canned",
    "settings.sales",
    "settings.helpdesk",
    "company.export_data",
)

ROOT_MENU = [
    MenuItem(_("Dashboard"), "root:dashboard", "ti-layout-dashboard", "root.dashboard", exact=True),
    MenuItem(_("Companies"), "root:companies", "ti-building", "root.companies.view"),
    MenuItem(_("Plans"), "root:plans", "ti-package", "root.plans.manage"),
    MenuItem(_("Billing"), "root:billing", "ti-receipt", "root.billing.manage"),
    MenuItem(_("Reports"), "root:reports", "ti-chart-bar", "root.reports.view"),
    MenuItem(_("Root staff"), "root:staff", "ti-users", "root.staff.manage"),
    MenuItem(_("Settings"), "root:settings", "ti-settings", "root.settings.manage"),
    MenuItem(_("Audit log"), "root:audit_log", "ti-history", "root.audit.view"),
    MenuItem(_("System"), "root:system", "ti-heartbeat", "root.system.view"),
    MenuItem(_("Fix list"), "root:feedback", "ti-bug", "root.feedback.manage"),
    MenuItem(_("Pilot"), "root:pilot", "ti-flag", "root.feedback.manage"),
]

APP_MENU = [
    MenuItem(_("Dashboard"), "app:dashboard", "ti-layout-dashboard", "dashboard.view", exact=True),
    MenuItem(_("Inbox"), "app:inbox", "ti-inbox", "inbox.view_assigned"),
    MenuItem(_("Contacts"), "app:contacts", "ti-address-book", "contacts.view"),
    MenuItem(_("Accounts"), "app:accounts", "ti-building-store", "contacts.view"),
    MenuItem(_("Deals"), "app:deals", "ti-briefcase", "deals.view_own", feature="sales"),
    MenuItem(_("Tickets"), "app:tickets", "ti-ticket", "tickets.view_own", feature="helpdesk"),
    MenuItem(_("Tasks"), "app:tasks", "ti-checklist", "tasks.manage"),
    MenuItem(_("Campaigns"), "app:campaigns", "ti-speakerphone", "campaigns.create", feature="campaigns"),
    MenuItem(_("Automation"), "app:automation", "ti-robot", "automation.manage", feature="automation"),
    MenuItem(_("Reports"), "app:reports", "ti-chart-bar", "reports.view_own"),
    MenuItem(_("Settings"), "app:settings", "ti-settings", COMPANY_SETTINGS_PERMS),
]

EXPIRED_MENU = [
    MenuItem(_("Billing"), "app:settings_billing", "ti-receipt", "settings.billing"),
]


def build_menu(request) -> list[dict]:
    user = request.user
    if not user.is_authenticated:
        return []
    items = ROOT_MENU if user.is_root_user else APP_MENU
    company = getattr(request, "company", None)
    if company is not None and company.status == company.Status.EXPIRED:
        items = EXPIRED_MENU  # only billing opens until the company pays
    menu = []
    for item in items:
        perms = (item.perm,) if isinstance(item.perm, str) else (item.perm or ())
        if perms and not any(user.can(code) for code in perms):
            continue
        company = getattr(request, "company", None)
        if item.feature and (company is None or not company.has_feature(item.feature)):
            continue
        try:
            url = reverse(item.url_name)
        except NoReverseMatch:
            continue  # module not built yet
        active = request.path == url if item.exact else request.path.startswith(url)
        entry = {"label": item.label, "url": url, "icon": item.icon, "active": active, "badge": None}
        if item.url_name == "app:inbox" and getattr(request, "company", None) is not None:
            entry["badge"] = inbox_badge(request)
        menu.append(entry)
    return menu


def inbox_badge(request) -> int:
    """Conversations that need this person: their own with unread messages + unassigned ones."""
    from apps.inbox.services import folder_counts

    counts = folder_counts(request.user, request.company)
    return counts["mine_unread"] + counts["unassigned"]
