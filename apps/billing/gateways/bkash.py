"""bKash Tokenized Checkout (API v1.2.0-beta).

    POST {base}/tokenized/checkout/token/grant      headers username, password; body app_key, app_secret
    POST {base}/tokenized/checkout/create           -> paymentID, bkashURL (the payer goes there)
    the payer comes back to callbackURL?paymentID=...&status=success|failure|cancel
    POST {base}/tokenized/checkout/execute          paymentID -> trxID, transactionStatus "Completed"
    POST {base}/tokenized/checkout/payment/status   paymentID -> the same, to check later

Tokens are fetched for each call and never cached (no secret goes to Redis). Tested with a mocked
API only (tests/test_billing.py); check it once with a bKash sandbox account before going live.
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

OK = "0000"
WAITING_STATES = {"Initiated", "Inprogress", "Pending Authorized", "Authorized"}


class BkashGateway(Gateway):
    code = "bkash"
    label = "bKash"

    @classmethod
    def is_ready(cls, row) -> bool:
        return bool(
            row.bkash_enabled
            and row.bkash_app_key
            and row.bkash_app_secret
            and row.bkash_username
            and row.bkash_password
        )

    @property
    def base(self) -> str:
        return (settings.BKASH_SANDBOX_URL if self.row.bkash_sandbox else settings.BKASH_LIVE_URL).rstrip("/")

    def _token(self, client) -> str:
        response = client.post(
            f"{self.base}/tokenized/checkout/token/grant",
            headers={"username": self.row.bkash_username, "password": self.row.bkash_password},
            json={"app_key": self.row.bkash_app_key, "app_secret": self.row.bkash_app_secret},
        )
        data = _json(response)
        token = data.get("id_token")
        if not token:
            raise GatewayError(data.get("statusMessage") or _("bKash did not accept the merchant account."))
        return token

    def _call(self, path: str, body: dict) -> dict:
        try:
            with http.client() as client:
                token = self._token(client)
                response = client.post(
                    f"{self.base}/tokenized/checkout/{path}",
                    headers={"Authorization": token, "X-APP-Key": self.row.bkash_app_key},
                    json=body,
                )
                return _json(response)
        except GatewayError:
            raise
        except Exception as exc:  # noqa: BLE001 - every network problem is reported the same way
            raise GatewayError(_("bKash could not be reached. Please try again.")) from exc

    def start(self, payment, invoice) -> Started:
        data = self._call(
            "create",
            {
                "mode": "0011",
                "payerReference": invoice.number,
                "callbackURL": absolute("webhooks:payment_bkash"),
                "amount": f"{payment.amount:.2f}",
                "currency": "BDT",
                "intent": "sale",
                "merchantInvoiceNumber": payment.tran_id,
            },
        )
        if data.get("statusCode") != OK or not data.get("bkashURL") or not data.get("paymentID"):
            raise GatewayError(data.get("statusMessage") or _("bKash did not start the payment."))
        return Started(redirect_url=data["bkashURL"], gateway_ref=data["paymentID"], raw=_clean(data))

    def execute(self, payment) -> Verified:
        """After the payer came back with status=success: take the money."""
        data = self._call("execute", {"paymentID": payment.gateway_ref})
        verified = self._verified(data, payment)
        if verified.status == SUCCEEDED:
            return verified
        return self.check(payment)  # already executed, or a timeout: ask for the real state

    def check(self, payment) -> Verified:
        data = self._call("payment/status", {"paymentID": payment.gateway_ref})
        verified = self._verified(data, payment)
        if verified.status == PENDING and data.get("transactionStatus") in ("Initiated", "Authorized"):
            # The payer may have approved it while our callback was lost: try to complete it once.
            executed = self._verified(self._call("execute", {"paymentID": payment.gateway_ref}), payment)
            if executed.status == SUCCEEDED:
                return executed
        return verified

    def _verified(self, data: dict, payment) -> Verified:
        state = data.get("transactionStatus", "")
        raw = _clean(data)
        if data.get("statusCode") == OK and state == "Completed":
            if not same_amount(data.get("amount"), payment.amount):
                return Verified(FAILED, error=_("The amount paid does not match the invoice."), raw=raw)
            invoice_no = data.get("merchantInvoiceNumber")
            if invoice_no and invoice_no != payment.tran_id:
                return Verified(FAILED, error=_("bKash answered about another payment."), raw=raw)
            return Verified(SUCCEEDED, transaction_id=data.get("trxID", ""), method="bKash", raw=raw)
        if state in WAITING_STATES or (not state and data.get("statusCode") in (None, "")):
            return Verified(PENDING, raw=raw)
        if state == "Cancelled":
            return Verified(CANCELLED, error=_("The payment was cancelled."), raw=raw)
        return Verified(
            FAILED, error=data.get("statusMessage") or _("bKash did not complete the payment."), raw=raw
        )


def _json(response) -> dict:
    try:
        data = response.json()
    except ValueError as exc:
        raise GatewayError(_("bKash answered with something unexpected.")) from exc
    return data if isinstance(data, dict) else {}


def _clean(data: dict) -> dict:
    """What we keep of an answer: never tokens."""
    return {k: v for k, v in data.items() if "token" not in k.lower()}
