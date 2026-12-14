"""Company billing pages: /app/settings/billing/ (Owner, or anyone given settings.billing).

These pages also open when the company has expired: then they are the only pages that do
(apps.core.middleware.EXPIRED_ALLOWED_VIEWS), so the owner can pay and the company comes back.
"""

from __future__ import annotations

from django.contrib import messages
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from apps.companies.models import Company
from apps.core import platform
from apps.core.access import company_required
from apps.rbac.decorators import require_perm

from . import gateways, limits, services
from .forms import PlanChoiceForm, plan_queryset
from .models import Invoice, Payment
from .pdf import invoice_response


def _render(request, template: str, context: dict):
    """With the settings menu, unless the company expired (then billing is all there is)."""
    from apps.company_admin.views import settings_menu

    expired = request.company.status == Company.Status.EXPIRED
    menu = [] if expired else settings_menu(request)
    return render(request, template, {"settings_menu": menu, "expired": expired, **context})


def _plans(company) -> list[dict]:
    rows = []
    for plan in plan_queryset(company):
        rows.append(
            {
                "plan": plan,
                "current": plan.pk == company.plan_id,
                "prices": {str(m): str(services.price_for(plan, m)) for m in services.MONTH_CHOICES},
                "saves": plan.price_yearly > 0 and plan.price_yearly < plan.price_monthly * 12,
            }
        )
    return rows


def _invoice(request, invoice_id) -> Invoice:
    return get_object_or_404(
        Invoice.objects.select_related("plan"), company=request.company, public_id=invoice_id
    )


@company_required
@require_perm("settings.billing")
@require_GET
def billing_home(request):
    company = request.company
    plan_code = request.GET.get("plan") or company.plan.code
    form = PlanChoiceForm(
        company=company, initial={"plan": plan_code, "months": request.GET.get("months") or 1}
    )
    offer = _quote_for(company, plan_code, request.GET.get("months"))
    return _render(
        request,
        "billing/home.html",
        {
            "form": form,
            "standing": services.standing(company),
            "meters": limits.meters(company),
            "plans": _plans(company),
            "month_choices": services.MONTH_CHOICES,
            "offer": offer,
            "open_invoice": services.open_invoice(company),
            "invoices": company.invoices.select_related("plan")[:50],
            "payments": company.payments.select_related("invoice")[:20],
            "gateways": gateways.available(),
            "support_email": platform.value("support_email"),
            "support_phone": platform.value("support_phone"),
        },
    )


def _quote_for(company, plan_code: str | None, months) -> services.Quote | None:
    plan = plan_queryset(company).filter(code=plan_code).first() or company.plan
    try:
        months = int(months or 1)
    except (TypeError, ValueError):
        months = 1
    if months not in services.MONTH_CHOICES:
        months = 1
    return services.quote(company, plan, months)


@company_required
@require_perm("settings.billing")
@require_GET
def billing_quote(request):
    """The price box under the plan cards, for the plan and months chosen (HTMX)."""
    offer = _quote_for(request.company, request.GET.get("plan"), request.GET.get("months"))
    return render(request, "billing/partials/quote.html", {"offer": offer, "company": request.company})


@company_required
@require_perm("settings.billing")
@require_POST
def billing_invoice_create(request):
    form = PlanChoiceForm(request.POST, company=request.company)
    if not form.is_valid():
        messages.error(request, _("Choose a plan and how many months."))
        return redirect("app:settings_billing")
    try:
        invoice = services.create_invoice(
            request.company,
            form.cleaned_data["plan"],
            form.cleaned_data["months"],
            by=request.user,
            request=request,
        )
    except services.BillingError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("app:settings_billing")
    return redirect("app:billing_invoice", invoice_id=invoice.public_id)


@company_required
@require_perm("settings.billing")
@require_GET
def billing_invoice(request, invoice_id):
    invoice = _invoice(request, invoice_id)
    result = None
    wanted = request.GET.get("payment")
    if wanted:
        result = invoice.payments.filter(public_id=wanted).first() if _is_uuid(wanted) else None
    return _render(
        request,
        "billing/invoice.html",
        {
            "invoice": invoice,
            "payments": invoice.payments.all(),
            "result": result,
            "gateways": gateways.available() if invoice.is_open and invoice.amount > 0 else [],
            "support_email": platform.value("support_email"),
            "support_phone": platform.value("support_phone"),
        },
    )


def _is_uuid(value: str) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


@company_required
@require_perm("settings.billing")
@require_GET
def billing_invoice_pdf(request, invoice_id):
    invoice = _invoice(request, invoice_id)
    return invoice_response(request, invoice, download=request.GET.get("print") != "1")


@company_required
@require_perm("settings.billing")
@require_POST
def billing_pay(request, invoice_id):
    invoice = _invoice(request, invoice_id)
    try:
        url = services.start_payment(
            invoice, request.POST.get("gateway", ""), user=request.user, request=request
        )
    except services.BillingError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("app:billing_invoice", invoice_id=invoice.public_id)
    return HttpResponseRedirect(url)  # the gateway's own payment page


@company_required
@require_perm("settings.billing")
@require_POST
def billing_confirm(request, invoice_id):
    """An invoice with nothing to pay (unused time covers it)."""
    invoice = _invoice(request, invoice_id)
    try:
        services.apply_without_payment(invoice, by=request.user, request=request)
    except services.BillingError as exc:
        messages.error(request, " ".join(exc.messages))
    else:
        messages.success(request, _("Done. Your new plan works now."))
    return redirect("app:billing_invoice", invoice_id=invoice.public_id)


@company_required
@require_perm("settings.billing")
@require_POST
def billing_invoice_cancel(request, invoice_id):
    invoice = _invoice(request, invoice_id)
    if invoice.payments.filter(status=Payment.Status.PENDING).exists():
        messages.error(request, _("A payment for this invoice is still going on. Wait a few minutes."))
        return redirect("app:billing_invoice", invoice_id=invoice.public_id)
    try:
        services.void_invoice(invoice, by=request.user, request=request, reason=_("Cancelled by the company"))
    except services.BillingError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("app:billing_invoice", invoice_id=invoice.public_id)
    messages.success(request, _("The invoice is cancelled."))
    return redirect(reverse("app:settings_billing"))
