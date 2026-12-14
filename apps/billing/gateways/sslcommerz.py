"""SSLCommerz (cards, mobile banking, internet banking), API v4.

    POST {base}/gwprocess/v4/api.php            -> GatewayPageURL (the payer goes there)
    the payer's browser comes back to success_url / fail_url / cancel_url (a POST with tran_id, val_id)
    SSLCommerz also calls ipn_url from its server
    GET  {base}/validator/api/validationserverAPI.php?val_id=...           -> status VALID / VALIDATED
    GET  {base}/validator/api/merchantTransIDvalidationAPI.php?tran_id=... -> the same, by our reference

A payment counts only when the validation API says VALID or VALIDATED for our tran_id, in taka, for
the invoice amount. Tested with a mocked API only; check it with a sandbox store before going live.
"""

from __future__ import annotations

from django.conf import settings
from django.utils.translation import gettext as _

from apps.channels import http

from .base import (
    CANCELLED,
    FAILED,
    PENDING,
    SUCCEEDED,
    Gateway,
    GatewayError,
    Started,
    Verified,
    absolute,
    same_amount,
)

PAID_STATES = {"VALID", "VALIDATED"}


class SslcommerzGateway(Gateway):
    code = "sslcommerz"
    label = "SSLCommerz"

    @classmethod
    def is_ready(cls, row) -> bool:
        return bool(row.sslcommerz_enabled and row.sslcommerz_store_id and row.sslcommerz_store_password)

    @property
    def base(self) -> str:
        url = settings.SSLCOMMERZ_SANDBOX_URL if self.row.sslcommerz_sandbox else settings.SSLCOMMERZ_LIVE_URL
        return url.rstrip("/")

    def _auth(self) -> dict:
        return {"store_id": self.row.sslcommerz_store_id, "store_passwd": self.row.sslcommerz_store_password}

    def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            with http.client() as client:
                response = client.request(method, f"{self.base}/{path}", **kwargs)
                data = response.json()
        except ValueError as exc:
            raise GatewayError(_("SSLCommerz answered with something unexpected.")) from exc
        except Exception as exc:  # noqa: BLE001
            raise GatewayError(_("SSLCommerz could not be reached. Please try again.")) from exc
        return data if isinstance(data, dict) else {}

    def start(self, payment, invoice) -> Started:
        company = invoice.company
        bill_to = invoice.bill_to or {}
        back = "webhooks:payment_sslcommerz_return"
        data = self._request(
            "POST",
            "gwprocess/v4/api.php",
            data={
                **self._auth(),
                "total_amount": f"{payment.amount:.2f}",
                "currency": "BDT",
                "tran_id": payment.tran_id,
                "success_url": absolute(back, "?result=success"),
                "fail_url": absolute(back, "?result=fail"),
                "cancel_url": absolute(back, "?result=cancel"),
                "ipn_url": absolute("webhooks:payment_sslcommerz"),
                "cus_name": bill_to.get("name") or company.name,
                "cus_email": bill_to.get("email") or company.email,
                "cus_phone": bill_to.get("phone") or company.phone,
                "cus_add1": (bill_to.get("address") or "Dhaka")[:200],
                "cus_city": "Dhaka",
                "cus_country": "Bangladesh",
                "shipping_method": "NO",
                "num_of_item": 1,
                "product_name": f"{invoice.plan.name} ({invoice.number})",
                "product_category": "Software",
                "product_profile": "non-physical-goods",
                "value_a": invoice.number,
            },
        )
        if data.get("status") != "SUCCESS" or not data.get("GatewayPageURL"):
            raise GatewayError(data.get("failedreason") or _("SSLCommerz did not start the payment."))
        return Started(
            redirect_url=data["GatewayPageURL"],
            gateway_ref=str(data.get("sessionkey", ""))[:100],
            raw={k: v for k, v in data.items() if k in ("status", "sessionkey", "GatewayPageURL")},
        )

    def validate(self, payment, val_id: str) -> Verified:
        """The answer for a val_id the payer's browser or the IPN brought."""
        data = self._request(
            "GET",
            "validator/api/validationserverAPI.php",
            params={"val_id": val_id, **self._auth(), "format": "json"},
        )
        return self._verified(data, payment)

    def check(self, payment) -> Verified:
        data = self._request(
            "GET",
            "validator/api/merchantTransIDvalidationAPI.php",
            params={"tran_id": payment.tran_id, **self._auth(), "format": "json"},
        )
        items = data.get("element") or []
        for item in items:
            verified = self._verified(item, payment)
            if verified.status == SUCCEEDED:
                return verified
        if items:
            return self._verified(items[0], payment)
        return Verified(PENDING, raw=_clean(data))

    def _verified(self, data: dict, payment) -> Verified:
        raw = _clean(data)
        state = str(data.get("status", "")).upper()
        if state in PAID_STATES:
            if data.get("tran_id") != payment.tran_id:
                return Verified(FAILED, error=_("SSLCommerz answered about another payment."), raw=raw)
            if str(data.get("currency", "BDT")).upper() != "BDT" or not same_amount(
                data.get("amount"), payment.amount
            ):
                return Verified(FAILED, error=_("The amount paid does not match the invoice."), raw=raw)
            if str(data.get("risk_level", "0")) == "1":
                return Verified(
                    PENDING,
                    error=_("The bank marked this payment as risky. Our team checks it and confirms it."),
                    raw=raw,
                )
            method = data.get("card_type") or data.get("card_issuer") or "SSLCommerz"
            return Verified(
                SUCCEEDED, transaction_id=data.get("bank_tran_id", ""), method=method[:60], raw=raw
            )
        if state in ("PENDING", "UNATTEMPTED", ""):
            return Verified(PENDING, raw=raw)
        if state == "CANCELLED":
            return Verified(CANCELLED, error=_("The payment was cancelled."), raw=raw)
        return Verified(FAILED, error=data.get("error") or _("The payment did not go through."), raw=raw)


def _clean(data: dict) -> dict:
    hidden = {"store_passwd", "verify_key", "verify_sign", "verify_sign_sha2"}
    return {k: v for k, v in data.items() if k not in hidden}
