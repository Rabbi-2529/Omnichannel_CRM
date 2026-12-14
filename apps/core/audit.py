"""Audit log: apps.core.audit.log("company.created", request=request, obj=company)."""

from django.utils.translation import gettext_lazy as _

from .models import AuditLog
from .utils import get_client_ip, get_user_agent

IMPERSONATOR_SESSION_KEY = "impersonator_id"

# What the audit log page shows for each action (unknown actions show their code).
ACTION_LABELS = {
    "company.created": _("Company created"),
    "company.updated": _("Company details changed"),
    "company.plan_changed": _("Plan or limits changed"),
    "company.subscription_changed": _("Subscription changed"),
    "company.status.trial": _("Company set to trial"),
    "company.status.active": _("Company activated"),
    "company.status.suspended": _("Company suspended"),
    "company.status.expired": _("Subscription expired"),
    "company.status.closed": _("Company closed"),
    "company.purged": _("Closed company deleted"),
    "company.appearance_changed": _("Company look changed"),
    "plan.created": _("Plan created"),
    "plan.updated": _("Plan changed"),
    "plan.enabled": _("Plan enabled"),
    "plan.disabled": _("Plan disabled"),
    "impersonation.started": _("Logged in as user"),
    "impersonation.ended": _("Returned from log in as"),
    "root_user.created": _("Root staff added"),
    "root_user.updated": _("Root staff changed"),
    "root_user.role_changed": _("Root role changed"),
    "root_role.created": _("Root role created"),
    "root_role.updated": _("Root role changed"),
    "root_role.deleted": _("Root role deleted"),
    "settings.updated": _("Platform settings changed"),
    "settings.test_email_sent": _("Test email sent"),
    "user.invite_sent": _("Invite link sent"),
    "user.invite_accepted": _("Invite accepted"),
    "user.password_reset_sent": _("Password reset link sent"),
    "user.password_reset": _("Password reset"),
    "user.password_changed": _("Password changed"),
    "user.profile_updated": _("Profile changed"),
    "user.activated": _("User activated"),
    "user.deactivated": _("User deactivated"),
    "user.2fa_enabled": _("Two-factor login turned on"),
    "user.2fa_disabled": _("Two-factor login turned off"),
    "user.2fa_reset_by_command": _("Two-factor login reset"),
    "user.logout_other_devices": _("Other devices logged out"),
    "billing.invoice_created": _("Invoice made"),
    "billing.invoice_cancelled": _("Invoice cancelled"),
    "billing.invoice_paid": _("Invoice paid"),
    "billing.payment_started": _("Online payment started"),
    "billing.paid_twice": _("Invoice paid twice"),
    "company.export_requested": _("Data export asked for"),
    "company.export_downloaded": _("Data export downloaded"),
    "system.backup_started": _("Backup started by hand"),
    "system.drill_started": _("Restore drill started by hand"),
    "feedback.created": _("Problem reported"),
    "feedback.updated": _("Problem report answered"),
    "pilot.added": _("Company added to the pilot"),
    "pilot.ended": _("Pilot ended"),
    "pilot.resumed": _("Pilot resumed"),
    "pilot.removed": _("Company removed from the pilot"),
}


def log(action, *, request=None, actor=None, obj=None, company=None, changes=None, impersonator=None):
    if actor is None and request is not None:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            actor = user

    impersonator_id = getattr(impersonator, "pk", None)
    if impersonator_id is None and request is not None and hasattr(request, "session"):
        impersonator_id = request.session.get(IMPERSONATOR_SESSION_KEY)

    company_id = getattr(company, "pk", company)
    if company_id is None and obj is not None:
        is_company = obj._meta.label == "companies.Company"
        company_id = obj.pk if is_company else getattr(obj, "company_id", None)
    if company_id is None and actor is not None:
        company_id = getattr(actor, "company_id", None)

    object_id = ""
    if obj is not None:
        object_id = str(getattr(obj, "public_id", None) or obj.pk)

    entry = AuditLog.objects.create(
        company_id=company_id,
        actor=actor,
        impersonator_id=impersonator_id,
        action=action,
        object_type=obj._meta.label if obj is not None else "",
        object_id=object_id,
        object_repr=str(obj)[:255] if obj is not None else "",
        changes=changes or {},
        ip_address=get_client_ip(request),
        user_agent=get_user_agent(request),
    )
    from .realtime import push_to_root  # late import: realtime imports models that import this module

    push_to_root("root.audit.added", {"id": entry.pk})  # open audit log pages refresh themselves
    return entry
