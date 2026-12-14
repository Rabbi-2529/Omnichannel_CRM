"""Billing jobs run by Celery beat (apps.billing.tasks):

- hourly: periods that ended move to "past due" (grace days start, the grace notice goes out), and
  reminders go out 7, 3 and 1 days before a period ends (from 09:00 company time; once each).
  A paid plan also gets its renewal invoice with the first reminder, so paying is one click.
- every 5 minutes: online payments still waiting are checked with the gateway (the payer may have
  closed the browser before coming back). After a day without an answer they count as failed.

Expiry itself (after the grace days) stays in apps.companies.services.expire_due_subscriptions.
"""

from __future__ import annotations

import datetime as dt
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.companies.models import Company, Subscription

from . import gateways, limits, notices, services
from .gateways import base as gw
from .models import BillingReminder, Invoice, Payment

logger = logging.getLogger(__name__)

REMINDER_DAYS = (7, 3, 1)
REMINDER_HOUR = 9
S = Subscription.Status


def _latest(company: Company) -> Subscription | None:
    return company.subscriptions.order_by("-starts_at", "-id").first()


def _remember(company: Company, subscription: Subscription, days: int) -> bool:
    """True the first time only (a unique row per period and day)."""
    try:
        with transaction.atomic():
            BillingReminder.objects.create(company=company, subscription=subscription, days_before=days)
    except IntegrityError:
        return False
    return True


def mark_past_due(now: dt.datetime | None = None) -> list[Company]:
    """Paid periods that ended with nothing after them: past due, and the grace notice once."""
    now = now or timezone.now()
    moved = []
    subs = Subscription.objects.filter(
        status=S.ACTIVE, ends_at__isnull=False, ends_at__lte=now, company__status=Company.Status.ACTIVE
    ).select_related("company", "plan")
    for sub in subs:
        latest = _latest(sub.company)
        if latest is None or latest.pk != sub.pk:
            continue  # renewed: a newer period follows
        Subscription.objects.filter(pk=sub.pk, status=S.ACTIVE).update(status=S.PAST_DUE, updated_at=now)
        if _remember(sub.company, sub, 0):
            notices.send_grace(sub.company, sub)
        services.changed(sub.company, "past_due")
        moved.append(sub.company)
    return moved


def send_reminders(now: dt.datetime | None = None) -> int:
    now = now or timezone.now()
    sent = 0
    soon = now + dt.timedelta(days=max(REMINDER_DAYS) + 1)
    subs = Subscription.objects.filter(
        status__in=(S.TRIAL, S.ACTIVE),
        ends_at__gt=now,
        ends_at__lte=soon,
        company__status__in=Company.LOGIN_STATUSES,
    ).select_related("company", "plan")
    for sub in subs:
        company = sub.company
        latest = _latest(company)
        if latest is None or latest.pk != sub.pk:
            continue  # already renewed
        tz = limits.zone(company)
        local_now = now.astimezone(tz)
        days = (sub.ends_at.astimezone(tz).date() - local_now.date()).days
        if days not in REMINDER_DAYS or local_now.hour < REMINDER_HOUR:
            continue
        if not _remember(company, sub, days):
            continue
        invoice = None
        if sub.status == S.ACTIVE:
            invoice = services.open_invoice(company)
            if invoice is None:
                try:
                    invoice = services.create_invoice(company, company.plan, _months_of(company))
                except services.BillingError:
                    logger.warning("No renewal invoice for company %s", company.pk, exc_info=True)
        notices.send_reminder(company, sub, days, invoice)
        sent += 1
    return sent


def _months_of(company: Company) -> int:
    """Renew for as long as last time (1 month if never paid through an invoice)."""
    last = company.invoices.filter(status=Invoice.Status.PAID).order_by("-paid_at").first()
    return last.months if last and last.months in services.MONTH_CHOICES else 1


def check_pending_payments(now: dt.datetime | None = None) -> int:
    now = now or timezone.now()
    settled = 0
    waiting = Payment.objects.filter(
        status=Payment.Status.PENDING,
        gateway__in=(Payment.Gateway.BKASH, Payment.Gateway.SSLCOMMERZ),
        created_at__lte=now - dt.timedelta(minutes=2),
        created_at__gte=now - dt.timedelta(days=2),
    ).exclude(gateway_ref="", gateway=Payment.Gateway.BKASH)
    for payment in waiting:
        gateway = gateways.get(payment.gateway, ready_only=False)
        if gateway is None:
            continue
        try:
            verified = gateway.check(payment)
        except gw.GatewayError:
            continue
        if verified.status == gw.PENDING and payment.created_at < now - dt.timedelta(days=1):
            verified = gw.Verified(gw.FAILED, error="Not completed within a day.", raw=verified.raw)
        if services.confirm_payment(payment, verified):
            settled += 1
    return settled
