"""Where the payment gateways send the payer back, and SSLCommerz's server-to-server notice (IPN).

/webhooks/payments/bkash/                       GET  ?paymentID=...&status=success|failure|cancel
/webhooks/payments/sslcommerz/return/?result=   POST from the payer's browser (tran_id, val_id)
/webhooks/payments/sslcommerz/                  POST from SSLCommerz's server (IPN)

Nothing sent here is believed: the payment is looked up by our own reference and then confirmed
with the gateway's API (bKash execute / status, SSLCommerz validation). These pages need no login
(a browser coming back from a bank may not send the session cookie) and no CSRF token (the POSTs
come from the gateway's site).
"""

from __future__ import annotations

from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.core.ratelimit import limit_failures

from . import gateways, services
from .gateways import base as gw
from .models import Payment


def _back_to_invoice(payment: Payment):
    url = reverse("app:billing_invoice", args=[payment.invoice.public_id])
    return redirect(f"{url}?payment={payment.public_id}", permanent=False)


@csrf_exempt
@limit_failures("pay-return")
@require_GET
def bkash_callback(request):
    payment_id = request.GET.get("paymentID", "")
    payment = (
        Payment.objects.filter(gateway=Payment.Gateway.BKASH, gateway_ref=payment_id)
        .select_related("invoice")
        .first()
        if payment_id
        else None
    )
    if payment is None:
        raise Http404
    status = request.GET.get("status", "")
    if status == "success":
        gateway = gateways.get("bkash", ready_only=False)
        try:
            verified = gateway.execute(payment)
        except gw.GatewayError as exc:
            verified = gw.Verified(gw.PENDING, error=str(exc))  # the 5-minute check finishes it
    elif status == "cancel":
        verified = gw.Verified(gw.CANCELLED, error=_("You cancelled the payment."))
    else:
        verified = gw.Verified(gw.FAILED, error=_("bKash did not complete the payment."))
    services.confirm_payment(payment, verified)
    return _back_to_invoice(payment)


def _sslcommerz_payment(request) -> Payment | None:
    tran_id = request.POST.get("tran_id", "")
    if not tran_id:
        return None
    return (
        Payment.objects.filter(gateway=Payment.Gateway.SSLCOMMERZ, tran_id=tran_id)
        .select_related("invoice")
        .first()
    )


def _sslcommerz_verified(payment: Payment, request, result: str) -> gw.Verified:
    val_id = request.POST.get("val_id", "")
    if result == "success" and val_id:
        try:
            return gateways.get("sslcommerz", ready_only=False).validate(payment, val_id)
        except gw.GatewayError as exc:
            return gw.Verified(gw.PENDING, error=str(exc))
    if result == "cancel":
        return gw.Verified(gw.CANCELLED, error=_("You cancelled the payment."))
    if result == "success":  # no val_id: ask by our reference instead
        try:
            return gateways.get("sslcommerz", ready_only=False).check(payment)
        except gw.GatewayError as exc:
            return gw.Verified(gw.PENDING, error=str(exc))
    return gw.Verified(
        gw.FAILED, error=request.POST.get("error", "")[:200] or _("The payment did not go through.")
    )


@csrf_exempt
@limit_failures("pay-return")
@require_POST
def sslcommerz_return(request):
    payment = _sslcommerz_payment(request)
    if payment is None:
        raise Http404
    services.confirm_payment(payment, _sslcommerz_verified(payment, request, request.GET.get("result", "")))
    return _back_to_invoice(payment)


@csrf_exempt
@limit_failures("pay-ipn")
@require_POST
def sslcommerz_ipn(request):
    payment = _sslcommerz_payment(request)
    if payment is None:
        return HttpResponse("unknown transaction", status=404, content_type="text/plain")
    state = str(request.POST.get("status", "")).upper()
    result = "success" if request.POST.get("val_id") else ("cancel" if state == "CANCELLED" else "fail")
    services.confirm_payment(payment, _sslcommerz_verified(payment, request, result))
    return HttpResponse("OK", content_type="text/plain")
