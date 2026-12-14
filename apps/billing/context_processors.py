"""The billing banner at the top of company pages, for people who can pay (Owner / settings.billing):
the trial or plan ends within 7 days, the plan ended (grace days), or this month's messages are
nearly used up. Everyone else sees nothing; the billing page shows its own status instead."""

from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from apps.companies.models import Company

SOON_DAYS = 7
MESSAGES_WARN = 90


def billing_notice(request) -> dict:
    company = getattr(request, "company", None)
    user = getattr(request, "user", None)
    if company is None or user is None or not user.is_authenticated or not user.can("settings.billing"):
        return {}
    if company.status not in (Company.Status.TRIAL, Company.Status.ACTIVE):
        return {}
    billing_url = reverse("app:settings_billing")
    if request.path.startswith(billing_url) or request.headers.get("HX-Request"):
        return {}
    return {"billing_notice": _notice(company, billing_url)}


def _notice(company, url: str) -> dict | None:
    from . import limits, services

    state = services.standing(company)
    if state.status == "grace":
        return {
            "level": "danger",
            "icon": "ti-alert-triangle",
            "text": _(
                "Your plan ended on %(end)s. Renew by %(grace)s; after that only the billing page opens."
            )
            % {"end": state.ends_text, "grace": state.grace_text},
            "action": _("Renew now"),
            "url": url,
        }
    if state.days_left is not None and 0 <= state.days_left <= SOON_DAYS:
        when = ngettext("in %(n)s day", "in %(n)s days", state.days_left) % {"n": state.days_left}
        if state.status == Company.Status.TRIAL:
            text = _("Your free trial ends on %(date)s (%(when)s).") % {"date": state.ends_text, "when": when}
            action = _("Choose a plan")
        else:
            text = _("Your %(plan)s plan ends on %(date)s (%(when)s).") % {
                "plan": state.plan.name,
                "date": state.ends_text,
                "when": when,
            }
            action = _("Renew")
        return {"level": "warning", "icon": "ti-calendar-time", "text": text, "action": action, "url": url}
    limit = company.limit("monthly_messages")
    used = limits.messages_used(company)
    if limit > 0 and used * 100 >= limit * MESSAGES_WARN:
        percent = min(100, used * 100 // limit)
        return {
            "level": "danger" if used >= limit else "warning",
            "icon": "ti-message-exclamation",
            "text": _("You have used %(percent)s%% of this month's %(limit)s messages.")
            % {"percent": percent, "limit": f"{limit:,}"},
            "action": _("Upgrade"),
            "url": url,
        }
    return None
