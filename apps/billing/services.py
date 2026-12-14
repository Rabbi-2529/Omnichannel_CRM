"""Billing (Phase 10): prices, invoices, payments, and what a paid invoice does.

A company pays an **invoice**. When the invoice is paid (online, by root, or with nothing to pay),
`apply_invoice` turns it into a new paid period (a Subscription row), moves the company to the
invoice's plan and makes it usable again if it had expired. Everything else (reminders, root's
manual payments, the gateways' callbacks, the 5-minute check) ends in that one function, which
locks the invoice so it can only happen once.

Kinds of invoice:
- renewal: the same plan; the new period starts when the current one ends (or now, if it ended);
- plan change: another plan, starting now; unused paid time is taken off the price, and credit
  beyond the price becomes extra days on the new plan;
- new: the first paid period (after a trial, or after the company expired), starting now.
"""

from __future__ import annotations

import datetime as dt
import secrets
from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.translation import gettext as _

from apps.companies.models import Company, Plan, Subscription
from apps.companies.services import end_of_day, notify_changed
from apps.core import audit, platform
from apps.core.realtime import push_to_company, push_to_root

from . import limits
from .gateways import base as gw
from .models import Invoice, InvoiceCounter, Payment

CENT = Decimal("0.01")
MONTH_CHOICES = (1, 3, 6, 12)
PAY_WITHIN_DAYS = 3  # a plan change or a first period: pay within 3 days
S = Subscription.Status


class BillingError(ValidationError):
    pass


# --- Prices and periods ---------------------------------------------------------------------------
def price_for(plan: Plan, months: int) -> Decimal:
    """12 months cost the yearly price when the plan has one; otherwise the monthly price times months."""
    yearly, monthly = Decimal(str(plan.price_yearly or 0)), Decimal(str(plan.price_monthly or 0))
    if months == 12 and yearly > 0:
        return yearly.quantize(CENT)
    return (monthly * months).quantize(CENT)


def add_months(day: dt.date, months: int) -> dt.date:
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    last = (dt.date(year + month // 12, month % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(year, month, min(day.day, last))


def period_end(company: Company, start: dt.datetime, months: int, extra_days: int = 0) -> dt.datetime:
    """A period starting on 14 Dec ends at 23:59:59 on 13 Jan (company time), plus any extra days."""
    first_day = start.astimezone(limits.zone(company)).date()
    last_day = add_months(first_day, months) - dt.timedelta(days=1) + dt.timedelta(days=extra_days)
    return end_of_day(last_day, company.timezone)


def paid_periods(company: Company, now: dt.datetime | None = None):
    """Paid periods not over yet (running now or paid in advance)."""
    now = now or timezone.now()
    return (
        company.subscriptions.filter(status__in=(S.ACTIVE, S.PAST_DUE))
        .exclude(ends_at__lte=now)
        .select_related("plan")
        .order_by("starts_at", "id")
    )


def paid_until(company: Company, now: dt.datetime | None = None) -> dt.datetime | None:
    """The end of the last paid period not over yet (None: none, or one with no end)."""
    ends = [sub.ends_at for sub in paid_periods(company, now)]
    if not ends or any(end is None for end in ends):
        return None
    return max(ends)


def unused_parts(company: Company, now: dt.datetime | None = None) -> list[dict]:
    """What is left of the paid periods, in taka: the time not used yet, at the price paid."""
    now = now or timezone.now()
    parts = []
    for sub in paid_periods(company, now):
        if sub.ends_at is None or sub.price <= 0:
            continue
        total = (sub.ends_at - sub.starts_at).total_seconds()
        left = (sub.ends_at - max(now, sub.starts_at)).total_seconds()
        if total <= 0 or left <= 0:
            continue
        value = (sub.price * Decimal(left) / Decimal(total)).quantize(CENT, ROUND_DOWN)
        if value > 0:
            parts.append(
                {
                    "subscription": sub.pk,
                    "plan": sub.plan.name,
                    "until": sub.ends_at.isoformat(),
                    "amount": str(value),
                }
            )
    return parts


# --- Quotes ---------------------------------------------------------------------------------------
@dataclass
class Quote:
    plan: Plan
    months: int
    kind: str
    subtotal: Decimal
    credit: Decimal = Decimal("0")
    credit_parts: list = field(default_factory=list)
    extra_days: int = 0
    starts_at: dt.datetime | None = None  # None: when paid
    warnings: list = field(default_factory=list)

    @property
    def amount(self) -> Decimal:
        return max(Decimal("0"), self.subtotal - self.credit)

    @property
    def credit_total(self) -> Decimal:
        return sum((Decimal(part["amount"]) for part in self.credit_parts), Decimal("0"))

    def lines(self) -> list[dict]:
        rows = [{"kind": "plan", "plan": self.plan.name, "months": self.months, "amount": str(self.subtotal)}]
        if self.credit:
            plans = sorted({part["plan"] for part in self.credit_parts})
            rows.append({"kind": "credit", "plan": ", ".join(plans), "amount": str(-self.credit)})
        if self.extra_days:
            rows.append({"kind": "extra_days", "days": self.extra_days, "amount": "0.00"})
        return rows


def quote(company: Company, plan: Plan, months: int, now: dt.datetime | None = None) -> Quote:
    now = now or timezone.now()
    running = [sub for sub in paid_periods(company, now) if sub.ends_at is not None]
    usable = company.status in (Company.Status.ACTIVE, Company.Status.TRIAL)
    if plan.pk == company.plan_id and running and usable and all(s.plan_id == plan.pk for s in running):
        kind = Invoice.Kind.RENEWAL
        starts = max(sub.ends_at for sub in running) + dt.timedelta(seconds=1)
    elif running and usable:
        kind = Invoice.Kind.CHANGE
        starts = None
    else:
        kind = Invoice.Kind.NEW
        starts = None
    subtotal = price_for(plan, months)
    result = Quote(plan=plan, months=months, kind=kind, subtotal=subtotal, starts_at=starts)
    if kind == Invoice.Kind.CHANGE:
        result.credit_parts = unused_parts(company, now)
        result.credit = min(result.credit_total, subtotal)
        leftover = result.credit_total - result.credit
        per_day = Decimal(str(plan.price_monthly or 0)) / 30
        if leftover > 0 and per_day > 0:
            result.extra_days = int(leftover / per_day)
    result.warnings = limits.change_warnings(company, plan)
    return result


def line_text(line: dict) -> str:
    """An invoice line as people read it, in the reader's language."""
    from django.utils.translation import ngettext

    if line.get("kind") == "plan":
        months = int(line.get("months") or 1)
        return ngettext("%(plan)s plan, %(n)s month", "%(plan)s plan, %(n)s months", months) % {
            "plan": line.get("plan", ""),
            "n": months,
        }
    if line.get("kind") == "credit":
        return _("Unused paid time on %(plan)s") % {"plan": line.get("plan", "")}
    if line.get("kind") == "extra_days":
        days = int(line.get("days") or 0)
        return ngettext(
            "Credit beyond the price: %(n)s extra day", "Credit beyond the price: %(n)s extra days", days
        ) % {"n": days}
    return str(line.get("text", ""))


# --- Invoices -------------------------------------------------------------------------------------
def next_number(now: dt.datetime | None = None) -> str:
    year = timezone.localtime(now or timezone.now()).year
    InvoiceCounter.objects.get_or_create(year=year)
    counter = InvoiceCounter.objects.select_for_update().get(year=year)
    counter.last += 1
    counter.save(update_fields=["last"])
    return f"INV-{year}-{counter.last:05d}"


def open_invoice(company: Company) -> Invoice | None:
    return company.invoices.filter(status=Invoice.Status.OPEN).select_related("plan").first()


def create_invoice(
    company: Company,
    plan: Plan,
    months: int,
    *,
    by=None,
    request=None,
    price: Decimal | None = None,
    note: str = "",
    max_months: int = 12,
) -> Invoice:
    """An invoice for `months` of `plan`. An older unpaid invoice of the company is cancelled
    (one open invoice at a time). `price` (root only) replaces the plan's price."""
    if not 1 <= int(months) <= max_months:
        raise BillingError({"months": _("Choose between 1 and %(n)s months.") % {"n": max_months}})
    if not plan.is_active and plan.pk != company.plan_id:
        raise BillingError({"plan": _("This plan is not active.")})
    if company.status == Company.Status.CLOSED:
        raise BillingError(_("This company is closed."))
    now = timezone.now()
    offer = quote(company, plan, int(months), now)
    if price is not None:
        offer.subtotal = Decimal(price).quantize(CENT)
        offer.credit = min(offer.credit, offer.subtotal)
    tz = limits.zone(company)
    today = now.astimezone(tz).date()
    if offer.kind == Invoice.Kind.RENEWAL and offer.starts_at:
        due = max(today, (offer.starts_at - dt.timedelta(seconds=1)).astimezone(tz).date())
    else:
        due = today + dt.timedelta(days=PAY_WITHIN_DAYS)
    with transaction.atomic():
        replaced = list(company.invoices.select_for_update().filter(status=Invoice.Status.OPEN))
        number = next_number(now)
        invoice = Invoice.objects.create(
            company=company,
            number=number,
            kind=offer.kind,
            plan=plan,
            months=int(months),
            lines=offer.lines(),
            subtotal=offer.subtotal,
            credit=offer.credit,
            amount=offer.amount,
            credit_parts=offer.credit_parts,
            extra_days=offer.extra_days,
            issued_at=now,
            due_date=due,
            bill_to=bill_to(company),
            note=note[:255],
            created_by=by,
        )
        for old in replaced:
            old.status = Invoice.Status.VOID
            old.note = (_("Replaced by %(number)s") % {"number": number})[:255]
            old.save(update_fields=["status", "note", "updated_at"])
        audit.log(
            "billing.invoice_created",
            request=request,
            actor=by,
            company=company,
            obj=invoice,
            changes={
                "number": number,
                "plan": plan.code,
                "months": int(months),
                "amount": str(invoice.amount),
                "kind": invoice.kind,
                "replaced": [old.number for old in replaced],
            },
        )
        transaction.on_commit(lambda: changed(company, "invoice"))
    return invoice


def bill_to(company: Company) -> dict:
    owner = company.owner
    return {
        "name": company.name,
        "email": company.email,
        "phone": company.phone,
        "address": company.address,
        "contact": owner.full_name if owner else "",
    }


def void_invoice(invoice: Invoice, *, by=None, request=None, reason: str = "") -> Invoice:
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().get(pk=invoice.pk)
        if invoice.status != Invoice.Status.OPEN:
            raise BillingError(_("Only an unpaid invoice can be cancelled."))
        invoice.status = Invoice.Status.VOID
        invoice.note = (reason or invoice.note)[:255]
        invoice.save(update_fields=["status", "note", "updated_at"])
        audit.log(
            "billing.invoice_cancelled",
            request=request,
            actor=by,
            company=invoice.company,
            obj=invoice,
            changes={"number": invoice.number, "reason": reason},
        )
        transaction.on_commit(lambda: changed(invoice.company, "invoice"))
    return invoice


def changed(company: Company, what: str) -> None:
    """Open billing pages (the company's and root's) reload their numbers."""
    push_to_company(company.pk, "billing.changed", {"what": what})
    push_to_root("root.billing.changed", {"id": str(company.public_id), "what": what})


# --- Paying ---------------------------------------------------------------------------------------
def new_tran_id(prefix: str = "P") -> str:
    return f"{prefix}{timezone.now():%y%m%d}{secrets.token_hex(6).upper()}"


def start_payment(invoice: Invoice, gateway_code: str, *, user=None, request=None) -> str:
    """Start paying an invoice online. Returns the gateway page the payer goes to."""
    from . import gateways

    if invoice.status != Invoice.Status.OPEN:
        raise BillingError(_("This invoice is not waiting for payment."))
    if invoice.amount <= 0:
        raise BillingError(_("Nothing to pay on this invoice."))
    gateway = gateways.get(gateway_code)
    if gateway is None:
        raise BillingError(_("This way of paying is not available."))
    payment = Payment.objects.create(
        company=invoice.company,
        invoice=invoice,
        gateway=gateway.code,
        amount=invoice.amount,
        currency=invoice.currency,
        tran_id=new_tran_id(),
        started_by=user,
    )
    try:
        started = gateway.start(payment, invoice)
    except gw.GatewayError as exc:
        payment.status = Payment.Status.FAILED
        payment.error = str(exc)[:300]
        payment.save(update_fields=["status", "error", "updated_at"])
        raise BillingError(str(exc)) from exc
    payment.gateway_ref = started.gateway_ref
    payment.raw = {"start": started.raw}
    payment.save(update_fields=["gateway_ref", "raw", "updated_at"])
    audit.log(
        "billing.payment_started",
        request=request,
        actor=user,
        company=invoice.company,
        obj=invoice,
        changes={"number": invoice.number, "gateway": gateway.code, "amount": str(payment.amount)},
    )
    return started.redirect_url


def confirm_payment(payment: Payment, verified: gw.Verified) -> bool:
    """Store what the gateway's API said. Returns True when this call made the payment succeed.
    A success always wins (the money was taken), even over an earlier failure or cancel."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().select_related("invoice").get(pk=payment.pk)
        payment.raw = {**(payment.raw or {}), "last": verified.raw}
        if payment.status == Payment.Status.SUCCEEDED:
            return False
        if verified.status == gw.SUCCEEDED:
            payment.status = Payment.Status.SUCCEEDED
            payment.transaction_id = verified.transaction_id[:100]
            payment.method = verified.method[:60]
            payment.error = ""
            payment.paid_at = timezone.now()
            payment.save()
            apply_invoice(payment.invoice, payment=payment)
            return True
        if verified.status in (gw.FAILED, gw.CANCELLED) and payment.status == Payment.Status.PENDING:
            payment.status = (
                Payment.Status.FAILED if verified.status == gw.FAILED else Payment.Status.CANCELLED
            )
        payment.error = (verified.error or payment.error)[:300]
        payment.save()
        transaction.on_commit(lambda: changed(payment.company, "payment"))
    return False


def record_manual_payment(
    invoice: Invoice,
    *,
    amount: Decimal,
    method: str,
    reference: str = "",
    note: str = "",
    by=None,
    request=None,
) -> Payment:
    """Root records money that came another way (bank transfer, cash, cheque)."""
    if invoice.status == Invoice.Status.PAID:
        raise BillingError(_("This invoice is already paid."))
    if Decimal(amount).quantize(CENT) != invoice.amount:
        raise BillingError(
            {
                "amount": _(
                    "Record the full amount of the invoice (%(amount)s). For another price, cancel it "
                    "and make a new invoice."
                )
                % {"amount": f"৳{invoice.amount:,.2f}"}
            }
        )
    with transaction.atomic():
        payment = Payment.objects.create(
            company=invoice.company,
            invoice=invoice,
            gateway=Payment.Gateway.MANUAL,
            status=Payment.Status.SUCCEEDED,
            amount=invoice.amount,
            currency=invoice.currency,
            tran_id=new_tran_id("M"),
            transaction_id=reference[:100],
            method=method[:60],
            note=note[:255],
            paid_at=timezone.now(),
            started_by=by,
        )
        apply_invoice(invoice, payment=payment, by=by, request=request)
    return payment


def apply_without_payment(invoice: Invoice, *, by=None, request=None) -> Subscription:
    """An invoice with nothing to pay (unused time covers it): confirming it is enough."""
    if invoice.amount > 0:
        raise BillingError(_("This invoice has an amount to pay."))
    if invoice.status != Invoice.Status.OPEN:
        raise BillingError(_("This invoice is not waiting for payment."))
    with transaction.atomic():
        payment = Payment.objects.create(
            company=invoice.company,
            invoice=invoice,
            gateway=Payment.Gateway.CREDIT,
            status=Payment.Status.SUCCEEDED,
            amount=Decimal("0"),
            tran_id=new_tran_id("C"),
            paid_at=timezone.now(),
            started_by=by,
        )
        return apply_invoice(invoice, payment=payment, by=by, request=request)


# --- What a paid invoice does ---------------------------------------------------------------------
def apply_invoice(
    invoice: Invoice, *, payment: Payment | None = None, by=None, request=None
) -> Subscription | None:
    """Turn a paid invoice into the new period, once. Call inside a transaction."""
    invoice = Invoice.objects.select_for_update().select_related("plan").get(pk=invoice.pk)
    company = Company.objects.select_for_update().get(pk=invoice.company_id)
    actor = by or (payment.started_by if payment else None)
    if invoice.status == Invoice.Status.PAID:
        # Paid twice (two tabs, or bKash after a bank transfer): keep the money on record, tell root.
        audit.log(
            "billing.paid_twice",
            request=request,
            actor=actor,
            company=company,
            obj=invoice,
            changes={"number": invoice.number, "payment": payment.tran_id if payment else ""},
        )
        transaction.on_commit(lambda: _alert_root_paid_twice(invoice, payment))
        return invoice.subscription
    now = timezone.now()
    was_void = invoice.status == Invoice.Status.VOID
    old_status, old_plan = company.status, company.plan

    if invoice.kind == Invoice.Kind.RENEWAL:
        current_end = paid_until(company, now)
        start = current_end + dt.timedelta(seconds=1) if current_end and current_end > now else now
    else:
        start = now
        credited = {int(part["subscription"]): Decimal(part["amount"]) for part in invoice.credit_parts}
        for sub in company.subscriptions.select_for_update().filter(
            status__in=(S.ACTIVE, S.PAST_DUE, S.TRIAL)
        ):
            if sub.ends_at is not None and sub.ends_at <= now:
                continue
            fields = ["ends_at", "updated_at"]
            if sub.starts_at > now:  # paid in advance, now replaced by the new plan
                # Closed at the change: a future start would make it look like the newest period
                # (Subscription is ordered by start), hiding the new one from expiry and reminders.
                sub.starts_at = sub.ends_at = now
                sub.status = S.CANCELLED
                fields += ["starts_at", "status"]
            else:
                sub.ends_at = now
            if sub.status == S.TRIAL:
                sub.trial_ends_at = now
                fields.append("trial_ends_at")
            if sub.pk in credited:
                sub.price = max(Decimal("0"), sub.price - credited[sub.pk])
                fields.append("price")
            sub.save(update_fields=fields)

    end = period_end(company, start, invoice.months, invoice.extra_days)
    leftover = sum((Decimal(p["amount"]) for p in invoice.credit_parts), Decimal("0")) - invoice.credit
    subscription = Subscription.objects.create(
        company=company,
        plan=invoice.plan,
        status=S.ACTIVE,
        starts_at=start,
        ends_at=end,
        grace_days=platform.value("grace_days") or 7,
        price=invoice.subtotal + max(Decimal("0"), leftover),
        note=(_("Invoice %(number)s") % {"number": invoice.number})[:255],
        created_by=actor,
    )
    company_fields = []
    if company.plan_id != invoice.plan_id:
        company.plan = invoice.plan
        company_fields.append("plan")
    if company.status in (Company.Status.TRIAL, Company.Status.ACTIVE, Company.Status.EXPIRED):
        company.status = Company.Status.ACTIVE  # suspended or closed companies stay as root left them
        company_fields.append("status")
    if company_fields:
        company.save(update_fields=[*company_fields, "updated_at"])

    invoice.status = Invoice.Status.PAID
    invoice.paid_at = now
    invoice.period_start, invoice.period_end = start, end
    invoice.subscription = subscription
    invoice.save(
        update_fields=["status", "paid_at", "period_start", "period_end", "subscription", "updated_at"]
    )
    audit.log(
        "billing.invoice_paid",
        request=request,
        actor=actor,
        company=company,
        obj=invoice,
        changes={
            "number": invoice.number,
            "amount": str(invoice.amount),
            "gateway": payment.gateway if payment else "",
            "transaction": payment.transaction_id if payment else "",
            "plan": [old_plan.code, invoice.plan.code],
            "status": [old_status, company.status],
            "period": [start.isoformat(), end.isoformat()],
            "was_cancelled": was_void,
        },
    )

    def after():
        notify_changed(company, "subscription")
        changed(company, "paid")
        from .notices import send_receipt

        send_receipt(invoice.pk)

    transaction.on_commit(after)
    return subscription


def _alert_root_paid_twice(invoice: Invoice, payment: Payment | None) -> None:
    from apps.accounts.models import User
    from apps.notifications.services import notify

    link = reverse("root:billing_invoice", args=[invoice.public_id])
    for user in User.objects.filter(level=User.Level.ROOT, status=User.Status.ACTIVE):
        if user.can("root.billing.manage"):
            notify(
                user,
                title=_("Invoice %(number)s was paid twice") % {"number": invoice.number},
                body=_("Check the payments and refund one of them."),
                link=link,
                kind="warning",
            )


# --- Status for pages and banners -----------------------------------------------------------------
@dataclass
class Standing:
    status: str  # trial / active / grace / expired / suspended / closed
    plan: Plan
    ends_at: dt.datetime | None
    grace_until: dt.datetime | None
    days_left: int | None

    @property
    def ends_text(self) -> str:
        return formats.date_format(timezone.localtime(self.ends_at), "j M Y") if self.ends_at else ""

    @property
    def grace_text(self) -> str:
        return formats.date_format(timezone.localtime(self.grace_until), "j M Y") if self.grace_until else ""


def standing(company: Company, now: dt.datetime | None = None) -> Standing:
    now = now or timezone.now()
    latest = company.subscriptions.order_by("-starts_at", "-id").first()
    ends = paid_until(company, now) if latest and latest.status != S.TRIAL else None
    if ends is None and latest is not None:
        ends = latest.ends_at
    grace_until = None
    if latest is not None and latest.ends_at is not None:
        grace_until = latest.ends_at + dt.timedelta(days=latest.grace_days)
    status = company.status
    if status == Company.Status.ACTIVE and latest is not None and latest.ends_at and latest.ends_at <= now:
        status = "grace"
    days_left = None
    if ends is not None:
        tz = limits.zone(company)
        days_left = (ends.astimezone(tz).date() - now.astimezone(tz).date()).days
    return Standing(
        status=status, plan=company.plan, ends_at=ends, grace_until=grace_until, days_left=days_left
    )
