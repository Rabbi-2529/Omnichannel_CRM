"""Company settings (/app/settings/): the settings menu, company profile and business hours."""

from dataclasses import dataclass

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from apps.companies.services import notify_changed
from apps.core import audit
from apps.core.access import company_required
from apps.rbac.decorators import require_perm

from .forms import BusinessHoursForm, CompanyProfileForm, TransferOwnershipForm


@dataclass(frozen=True)
class Section:
    label: str
    url_name: str
    icon: str
    perm: str
    hint: str = ""
    feature: str = ""  # shown only when the company's plan has this feature


# The settings menu. A section shows when the user has its permission and its page exists
# (sections of later phases appear by themselves once their URL is added).
SECTIONS = [
    Section(
        gettext_lazy("Company profile"),
        "app:settings_company",
        "ti-building",
        "settings.company",
        gettext_lazy("Name, logo, timezone, language"),
    ),
    Section(
        gettext_lazy("Business hours"),
        "app:settings_hours",
        "ti-clock",
        "settings.company",
        gettext_lazy("Opening times and holidays"),
    ),
    Section(
        gettext_lazy("Users"),
        "app:settings_users",
        "ti-users",
        "settings.users",
        gettext_lazy("People, invites, seats"),
    ),
    Section(
        gettext_lazy("Roles"),
        "app:settings_roles",
        "ti-id-badge-2",
        "settings.roles",
        gettext_lazy("What each role may do"),
    ),
    Section(
        gettext_lazy("Teams"),
        "app:settings_teams",
        "ti-users-group",
        "settings.teams",
        gettext_lazy("Groups for routing work"),
    ),
    Section(
        gettext_lazy("Tags"),
        "app:settings_tags",
        "ti-tags",
        "settings.tags",
        gettext_lazy("Labels for contacts"),
    ),
    Section(
        gettext_lazy("Custom fields"),
        "app:settings_fields",
        "ti-forms",
        "settings.fields",
        gettext_lazy("Extra details on contacts"),
    ),
    Section(
        gettext_lazy("Channels"),
        "app:settings_channels",
        "ti-plug-connected",
        "settings.channels",
        gettext_lazy("Website chat, SMS, email, WhatsApp, ..."),
    ),
    Section(
        gettext_lazy("Inbox"),
        "app:settings_inbox",
        "ti-inbox",
        "settings.company",
        gettext_lazy("Who gets new conversations, away message"),
    ),
    Section(
        gettext_lazy("Canned replies"),
        "app:settings_canned",
        "ti-message-bolt",
        "settings.canned",
        gettext_lazy("Saved answers for the reply box"),
    ),
    Section(
        gettext_lazy("Pipelines"),
        "app:settings_pipelines",
        "ti-layout-kanban",
        "settings.sales",
        gettext_lazy("Deal stages and chances"),
        feature="sales",
    ),
    Section(
        gettext_lazy("Products"),
        "app:settings_products",
        "ti-package",
        "settings.sales",
        gettext_lazy("What deals are made of"),
        feature="sales",
    ),
    Section(
        gettext_lazy("Billing"),
        "app:settings_billing",
        "ti-receipt",
        "settings.billing",
        gettext_lazy("Plan, usage, invoices and payments"),
    ),
    Section(
        gettext_lazy("Helpdesk"),
        "app:settings_helpdesk",
        "ti-lifebuoy",
        "settings.helpdesk",
        gettext_lazy("Ticket categories, SLA, ratings"),
        feature="helpdesk",
    ),
    Section(
        gettext_lazy("API keys"),
        "app:settings_api",
        "ti-key",
        "settings.api",
        gettext_lazy("Let your own programs use the CRM"),
        feature="api",
    ),
    Section(
        gettext_lazy("Webhooks"),
        "app:settings_webhooks",
        "ti-webhook",
        "settings.api",
        gettext_lazy("Tell your systems what happens, live"),
        feature="api",
    ),
    Section(
        gettext_lazy("Your data"),
        "app:settings_data",
        "ti-database-export",
        "company.export_data",
        gettext_lazy("Download everything in one file"),
    ),
]

SETTINGS_PERMS = tuple(sorted({section.perm for section in SECTIONS}))


def settings_menu(request) -> list[dict]:
    items = []
    for section in SECTIONS:
        if not request.user.can(section.perm):
            continue
        if section.feature and not request.company.has_feature(section.feature):
            continue
        try:
            url = reverse(section.url_name)
        except NoReverseMatch:
            continue
        items.append(
            {
                "label": section.label,
                "hint": section.hint,
                "icon": section.icon,
                "url": url,
                "active": request.path.startswith(url),
            }
        )
    return items


def render_settings(request, template: str, context: dict | None = None):
    """Render a settings page with the settings menu on the left."""
    return render(request, template, {"settings_menu": settings_menu(request), **(context or {})})


@company_required
def settings_home(request):
    menu = settings_menu(request)
    if not menu:
        raise PermissionDenied
    return redirect(menu[0]["url"])


# --- Company profile ------------------------------------------------------------------------------
@company_required
@require_perm("settings.company")
def company_profile(request):
    company = request.company
    form = CompanyProfileForm(request.POST or None, request.FILES or None, instance=company)
    if request.method == "POST" and form.is_valid():
        company_settings = company.settings
        settings_before = {f: getattr(company_settings, f) for f in CompanyProfileForm.SETTINGS_FIELDS}
        before = {f: _plain(getattr(company, f)) for f in form.Meta.fields}
        with transaction.atomic():
            form.save()
            for field in CompanyProfileForm.SETTINGS_FIELDS:
                setattr(company_settings, field, form.cleaned_data[field])
            company_settings.save(update_fields=[*CompanyProfileForm.SETTINGS_FIELDS, "updated_at"])
            changes = {
                f: [before[f], _plain(getattr(company, f))]
                for f in form.Meta.fields
                if before[f] != _plain(getattr(company, f))
            }
            changes |= {
                f: [settings_before[f], form.cleaned_data[f]]
                for f in CompanyProfileForm.SETTINGS_FIELDS
                if settings_before[f] != form.cleaned_data[f]
            }
            if changes:
                audit.log("company.profile_updated", request=request, obj=company, changes=changes)
                notify_changed(company, "profile")
        messages.success(request, _("The company profile is saved."))
        return redirect("app:settings_company")

    owner_form = None
    if request.user.can("company.transfer_ownership") and request.user.is_owner:
        owner_form = TransferOwnershipForm(owner=request.user)
    return render_settings(
        request, "company_admin/company.html", {"form": form, "owner_form": owner_form, "section": "company"}
    )


def _plain(value):
    if hasattr(value, "name") and not isinstance(value, str):  # files
        return value.name or ""
    return value


@company_required
@require_perm("company.transfer_ownership")
def transfer_ownership(request):
    from django.core.exceptions import ValidationError

    from .services import transfer_ownership as do_transfer

    if not request.user.is_owner:
        raise PermissionDenied
    form = TransferOwnershipForm(request.POST or None, owner=request.user)
    if request.method == "POST" and form.is_valid():
        new_owner = form.cleaned_data["new_owner"]
        try:
            do_transfer(request.company, new_owner, by=request.user, request=request)
        except ValidationError as error:
            for text in error.messages:
                messages.error(request, text)
        else:
            messages.success(
                request,
                _("%(name)s is now the owner. You are an Admin.") % {"name": new_owner.full_name},
            )
            return redirect("app:dashboard")
    for errors in form.errors.values():
        for text in errors:
            messages.error(request, text)
    return redirect("app:settings_company")


# --- Business hours -------------------------------------------------------------------------------
@company_required
@require_perm("settings.company")
def business_hours(request):
    company_settings = request.company.settings
    form = BusinessHoursForm(request.POST or None, company_settings=company_settings)
    if request.method == "POST" and form.is_valid():
        before = {"business_hours": company_settings.business_hours, "holidays": company_settings.holidays}
        company_settings.business_hours = form.cleaned_data["business_hours"]
        company_settings.holidays = form.cleaned_data["holidays"]
        company_settings.save(update_fields=["business_hours", "holidays", "updated_at"])
        after = {"business_hours": company_settings.business_hours, "holidays": company_settings.holidays}
        if before != after:
            audit.log(
                "company.hours_updated",
                request=request,
                obj=request.company,
                changes={k: [before[k], after[k]] for k in before if before[k] != after[k]},
            )
            notify_changed(request.company, "hours")
        messages.success(request, _("Business hours are saved."))
        return redirect("app:settings_hours")
    return render_settings(request, "company_admin/hours.html", {"form": form, "holidays": form.holidays})
