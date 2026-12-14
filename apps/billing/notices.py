"""Billing messages to the company: reminders before a period ends, the grace notice, the expiry
notice and the receipt. By email to the owner and everyone allowed to manage billing, and by SMS
to the owner's mobile through the platform's SMS account (Root -> Settings), when one is set."""

from __future__ import annotations

import logging

from django.conf import settings
from django.urls import reverse
from django.utils import formats, timezone, translation

from apps.channels import http
from apps.channels.adapters.sms import OK, api_base, gateway_number
from apps.core import platform
from apps.core.emails import queue_email

logger = logging.getLogger(__name__)


def billing_url() -> str:
    return f"{settings.SITE_URL}{reverse('app:settings_billing')}"


def recipients(company) -> list:
    """The owner and everyone else allowed to manage billing (active users only)."""
    people = []
    for user in company.users.filter(status="active").select_related("role"):
        if user.is_owner or user.can("settings.billing"):
            people.append(user)
    return people


def _day(value) -> str:
    return formats.date_format(timezone.localtime(value), "j F Y") if value else ""


def send(company, kind: str, context: dict, *, sms_text: str = "") -> int:
    """Email every billing person; SMS the owner. Returns how many emails were queued."""
    context = {
        "kind": kind,
        "company_name": company.name,
        "billing_url": billing_url(),
        **context,
    }
    sent = 0
    for user in recipients(company):
        queue_email(
            user.email, "billing", {**context, "full_name": user.full_name}, language=company.language
        )
        sent += 1
    owner = company.owner
    if sms_text and owner is not None and owner.mobile:
        send_platform_sms(owner.mobile, sms_text)
    return sent


def send_platform_sms(number: str, text: str) -> bool:
    """One SMS through the platform's own sms_server account. False when none is set or it failed."""
    row = platform.load()
    base, key = api_base(row.sms_api_url), row.sms_api_key
    if not base or not key or not number:
        return False
    try:
        with http.client() as client:
            response = client.post(
                f"{base}/send",
                data={
                    "api_key": key,
                    "senderid": row.sms_sender_id,
                    "contacts": gateway_number(number),
                    "msg": text,
                },
            )
            ok = str(response.json().get("code", "")) == OK
    except Exception:  # noqa: BLE001 - a reminder SMS must never stop the job
        logger.warning("Billing SMS to %s could not be sent", number[-4:], exc_info=True)
        return False
    return ok


def _sms(company, text: str) -> str:
    """SMS text in the company's language, with the brand in front."""
    return f"{platform.brand()['brand_name']}: {text} {billing_url()}"


def send_reminder(company, subscription, days: int, invoice=None) -> int:
    from django.utils.translation import gettext as _
    from django.utils.translation import ngettext

    trial = subscription.status == "trial"
    with translation.override(company.language):
        when = ngettext("in %(n)s day", "in %(n)s days", days) % {"n": days}
        if trial:
            text = _("your trial ends on %(date)s (%(when)s). Choose a plan:") % {
                "date": _day(subscription.ends_at),
                "when": when,
            }
        else:
            text = _("your %(plan)s plan ends on %(date)s (%(when)s). Renew:") % {
                "plan": subscription.plan.name,
                "date": _day(subscription.ends_at),
                "when": when,
            }
        sms = _sms(company, text)
    context = {
        "days": days,
        "plan": subscription.plan.name,
        "ends": _day(subscription.ends_at),
        "trial": trial,
        "invoice_number": invoice.number if invoice else "",
        "amount": f"{invoice.amount:,.2f}" if invoice else "",
        "pay_url": f"{settings.SITE_URL}{reverse('app:billing_invoice', args=[invoice.public_id])}"
        if invoice
        else "",
    }
    return send(company, "reminder", context, sms_text=sms)


def send_grace(company, subscription) -> int:
    from django.utils.translation import gettext as _

    grace_until = subscription.expires_at()
    with translation.override(company.language):
        sms = _sms(
            company,
            _("your plan ended. Renew by %(date)s to keep using the CRM:") % {"date": _day(grace_until)},
        )
    context = {
        "plan": subscription.plan.name,
        "ends": _day(subscription.ends_at),
        "grace_until": _day(grace_until),
    }
    return send(company, "grace", context, sms_text=sms)


def send_expired(company) -> int:
    from django.utils.translation import gettext as _

    with translation.override(company.language):
        sms = _sms(company, _("your subscription has expired. Your data is safe; renew to continue:"))
    return send(company, "expired", {"plan": company.plan.name}, sms_text=sms)


def send_receipt(invoice_id: int) -> int:
    from .models import Invoice

    invoice = Invoice.objects.select_related("company", "plan").filter(pk=invoice_id).first()
    if invoice is None:
        return 0
    payment = invoice.payments.filter(status="succeeded").order_by("-paid_at").first()
    context = {
        "invoice_number": invoice.number,
        "amount": f"{invoice.amount:,.2f}",
        "plan": invoice.plan.name,
        "period_start": _day(invoice.period_start),
        "period_end": _day(invoice.period_end),
        "method": _method(invoice.company, payment),
        "transaction": payment.transaction_id if payment else "",
        "invoice_url": f"{settings.SITE_URL}{reverse('app:billing_invoice', args=[invoice.public_id])}",
    }
    return send(invoice.company, "receipt", context)


def _method(company, payment) -> str:
    if payment is None:
        return ""
    with translation.override(company.language):
        label = str(payment.get_gateway_display())
    return f"{label} ({payment.method})" if payment.method and payment.method != label else label
