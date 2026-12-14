"""Root panel billing (Phase 10): every company's invoices and payments, manual payments, invoices made
by root (any price, with a note), cancelling. Needs root.billing.manage."""

from __future__ import annotations

import datetime as dt

from django.contrib import messages
from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET

from apps.billing import services
from apps.billing.forms import ManualPaymentForm, RootInvoiceForm
from apps.billing.models import Invoice, Payment
from apps.billing.pdf import invoice_response
from apps.companies.models import Company
from apps.core.access import root_required
from apps.rbac.decorators import require_perm

STATUS_FILTERS = (("", _("All")), ("open", _("To pay")), ("paid", _("Paid")), ("void", _("Cancelled")))


@root_required
@require_perm("root.billing.manage")
@require_GET
def billing(request):
    now = timezone.now()
    month_start = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    status = request.GET.get("status", "")
    invoices = Invoice.objects.select_related("company", "plan")
    if status in dict(STATUS_FILTERS) and status:
        invoices = invoices.filter(status=status)
    open_totals = Invoice.objects.filter(status=Invoice.Status.OPEN).aggregate(
        n=Count("id"), total=Sum("amount")
    )
    received = Payment.objects.filter(
        status=Payment.Status.SUCCEEDED, paid_at__gte=month_start, amount__gt=0
    ).aggregate(n=Count("id"), total=Sum("amount"))
    overdue = Invoice.objects.filter(status=Invoice.Status.OPEN, due_date__lt=timezone.localdate()).count()
    return render(
        request,
        "root/billing/billing.html",
        {
            "invoices": invoices[:500],
            "payments": Payment.objects.select_related("company", "invoice").exclude(
                gateway=Payment.Gateway.CREDIT
            )[:100],
            "status": status,
            "today": timezone.localdate(),
            "status_filters": STATUS_FILTERS,
            "open_count": open_totals["n"] or 0,
            "open_total": open_totals["total"] or 0,
            "received_count": received["n"] or 0,
            "received_total": received["total"] or 0,
            "overdue": overdue,
            "waiting": Payment.objects.filter(
                status=Payment.Status.PENDING, created_at__gte=now - dt.timedelta(days=2)
            ).count(),
            "grace_companies": Company.objects.filter(
                status=Company.Status.ACTIVE, subscriptions__status="past_due"
            )
            .distinct()
            .count(),
        },
    )


def _invoice(invoice_id) -> Invoice:
    return get_object_or_404(Invoice.objects.select_related("company", "plan"), public_id=invoice_id)


@root_required
@require_perm("root.billing.manage")
def billing_invoice(request, invoice_id):
    invoice = _invoice(invoice_id)
    form = ManualPaymentForm(initial={"amount": invoice.amount})
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "cancel":
            try:
                services.void_invoice(
                    invoice, by=request.user, request=request, reason=request.POST.get("reason", "")[:255]
                )
            except services.BillingError as exc:
                messages.error(request, " ".join(exc.messages))
            else:
                messages.success(request, _("The invoice is cancelled."))
            return redirect("root:billing_invoice", invoice_id=invoice.public_id)
        form = ManualPaymentForm(request.POST)
        if form.is_valid():
            try:
                services.record_manual_payment(
                    invoice,
                    amount=form.cleaned_data["amount"],
                    method=form.cleaned_data["method"],
                    reference=form.cleaned_data["reference"],
                    note=form.cleaned_data["note"],
                    by=request.user,
                    request=request,
                )
            except services.BillingError as exc:
                for field, errors in getattr(exc, "message_dict", {"__all__": exc.messages}).items():
                    for error in errors:
                        form.add_error(field if field in form.fields else None, error)
            else:
                messages.success(
                    request,
                    _("Payment recorded. %(company)s is paid until %(date)s.")
                    % {
                        "company": invoice.company.name,
                        "date": timezone.localtime(Invoice.objects.get(pk=invoice.pk).period_end).strftime(
                            "%d %b %Y"
                        ),
                    },
                )
                return redirect("root:billing_invoice", invoice_id=invoice.public_id)
    return render(
        request,
        "root/billing/invoice.html",
        {
            "invoice": invoice,
            "c": invoice.company,
            "payments": invoice.payments.all(),
            "form": form,
            "standing": services.standing(invoice.company),
        },
    )


@root_required
@require_perm("root.billing.manage")
@require_GET
def billing_invoice_pdf(request, invoice_id):
    return invoice_response(request, _invoice(invoice_id), download=request.GET.get("print") != "1")


@root_required
@require_perm("root.billing.manage")
def company_invoice(request, company_id):
    company = get_object_or_404(Company, public_id=company_id)
    form = RootInvoiceForm(
        request.POST or None, company=company, initial={"plan": company.plan.code, "months": 1}
    )
    if request.method == "POST" and form.is_valid():
        try:
            invoice = services.create_invoice(
                company,
                form.cleaned_data["plan"],
                form.cleaned_data["months"],
                by=request.user,
                request=request,
                price=form.cleaned_data["price"],
                note=form.cleaned_data["note"],
                max_months=24,
            )
        except services.BillingError as exc:
            for field, errors in getattr(exc, "message_dict", {"__all__": exc.messages}).items():
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
        else:
            messages.success(request, _("Invoice %(number)s is made.") % {"number": invoice.number})
            return redirect("root:billing_invoice", invoice_id=invoice.public_id)
    return render(
        request,
        "root/billing/invoice_form.html",
        {
            "c": company,
            "form": form,
            "standing": services.standing(company),
            "open_invoice": services.open_invoice(company),
        },
    )
