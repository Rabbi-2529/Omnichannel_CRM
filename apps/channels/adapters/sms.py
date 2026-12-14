"""SMS through the sms_server HTTP API, with the company's own API key (decision 8).

    {api_url}/send                 api_key, senderid, contacts, msg -> {"code": "445000", "campaign_id": ..}
    {api_url}/balance              api_key                          -> {"code": "445000", "balance": "12 tk"}
    {api_url}/sms-campaign-report   api_key, campaign_id, contacts    -> {"summary": ..., "reports": [...]}

Outgoing only (decision 9): no number receives SMS yet. Delivery reports are fetched by the
"sms-reports" background job every 2 minutes for 2 days after sending.
"""

from __future__ import annotations

import math

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop as N_

from .. import http
from .base import ChannelAdapter, ConnectError, SendError, SendResult

OK = "445000"

# sms_server error codes -> what we tell the agent.
ERRORS = {
    "445010": N_("The SMS API key is missing."),
    "445020": N_("The mobile number is missing."),
    "445030": N_("The sender ID is missing."),
    "445040": N_("The SMS API key is wrong, or API access is not turned on for it."),
    "445050": N_("The SMS account is suspended."),
    "445060": N_("The SMS account has expired."),
    "445080": N_("The sender ID is not valid."),
    "445090": N_("This SMS account may not use this sender ID."),
    "445110": N_("The mobile number is not valid."),
    "445120": N_("Not enough SMS balance. Please recharge."),
    "445130": N_("Your SMS reseller does not have enough balance."),
    "445160": N_("The message is too long for a masking sender ID (500 characters at most)."),
    "445170": N_("The message is empty."),
}
RETRY_CODES = {"445150"}  # "something went wrong" on their side


def is_unicode(text: str) -> bool:
    """Anything beyond plain ASCII (Bangla, emoji) goes as Unicode, like sms_server counts it."""
    return any(ord(ch) > 127 for ch in text or "")


def sms_parts(text: str) -> dict:
    """Parts and encoding, counted the way sms_server bills them."""
    length = len(text or "")
    if is_unicode(text):
        parts = 1 if length <= 70 else math.ceil(length / 67)
        encoding = "unicode"
    else:
        parts = 1 if length <= 160 else math.ceil(length / 153)
        encoding = "text"
    return {"length": length, "parts": parts if length else 0, "encoding": encoding}


def api_base(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    for tail in ("/send", "/balance", "/sms-campaign-report"):
        if url.endswith(tail):
            url = url[: -len(tail)]
    return url


def gateway_number(e164: str) -> str:
    """sms_server wants 8801XXXXXXXXX (no plus)."""
    return (e164 or "").lstrip("+")


class SmsAdapter(ChannelAdapter):
    type = "sms"
    label = "SMS"
    can_start = True
    supports_attachments = False

    @property
    def base(self) -> str:
        return api_base(self.channel.credential("api_url"))

    def _call(self, endpoint: str, params: dict) -> dict:
        params = {"api_key": self.channel.credential("api_key"), **params}
        with http.client() as client:
            response = client.post(f"{self.base}/{endpoint}", data=params)
            response.raise_for_status()
            try:
                return response.json()
            except ValueError as exc:
                raise ValueError("The SMS API did not answer with JSON.") from exc

    def send(self, message) -> SendResult:
        identity = message.conversation.identity
        number = identity.external_id if identity else message.conversation.contact.mobile
        if not number:
            raise SendError(_("This contact has no mobile number."))
        try:
            data = self._call(
                "send",
                {
                    "senderid": self.channel.credential("sender_id"),
                    "contacts": gateway_number(number),
                    "msg": message.body,
                },
            )
        except Exception as exc:  # noqa: BLE001 - every network problem is reported the same way
            raise SendError(_("The SMS server could not be reached."), retry=http.is_retryable(exc)) from exc
        code = str(data.get("code", ""))
        if code != OK:
            reason = ERRORS.get(code)
            reason = (
                _(reason) if reason else (data.get("message") or _("The SMS server refused the message."))
            )
            raise SendError(reason, retry=code in RETRY_CODES)
        info = sms_parts(message.body)
        return SendResult(
            provider_message_id=str(data.get("campaign_id", "")),
            payload={"sms": {**info, "number": gateway_number(number)}},
        )

    def send_bulk(self, numbers: list[str], text: str) -> str:
        """One text to many numbers in one call (campaigns). Returns sms_server's campaign id."""
        try:
            data = self._call(
                "send",
                {
                    "senderid": self.channel.credential("sender_id"),
                    "contacts": ",".join(gateway_number(n) for n in numbers),
                    "msg": text,
                },
            )
        except Exception as exc:  # noqa: BLE001
            raise SendError(_("The SMS server could not be reached."), retry=http.is_retryable(exc)) from exc
        code = str(data.get("code", ""))
        if code != OK:
            reason = ERRORS.get(code)
            reason = (
                _(reason) if reason else (data.get("message") or _("The SMS server refused the message."))
            )
            raise SendError(reason, retry=code in RETRY_CODES, code=code)
        return str(data.get("campaign_id", ""))

    def balance(self) -> str:
        data = self._call("balance", {})
        if str(data.get("code")) != OK:
            reason = ERRORS.get(str(data.get("code")))
            raise ConnectError(
                _(reason) if reason else data.get("message") or _("The SMS server refused the key.")
            )
        return str(data.get("balance", ""))

    @staticmethod
    def _row_status(row: dict) -> str | None:
        delivery = str(row.get("delivery_report") or "").upper()
        if row.get("send_status") == "pending":
            return None
        if delivery in ("DELIVERED", "SUCCESS"):
            return "delivered"
        if not row.get("success"):
            return "failed:" + str(row.get("gateway_status") or "")
        return None

    def report(self, campaign_id: str, number: str) -> str | None:
        """New status of one sent SMS (delivered / failed) or None while it is still on its way."""
        data = self._call("sms-campaign-report", {"campaign_id": campaign_id, "contacts": number})
        if str(data.get("code")) != OK:
            return None
        for row in data.get("reports") or []:
            return self._row_status(row)
        return None

    def report_many(self, campaign_id: str, numbers: list[str]) -> dict[str, str]:
        """{number: delivered | failed:<reason>} for the numbers of one send that are done."""
        data = self._call(
            "sms-campaign-report",
            {"campaign_id": campaign_id, "contacts": ",".join(gateway_number(n) for n in numbers)},
        )
        if str(data.get("code")) != OK:
            return {}
        result = {}
        for row in data.get("reports") or []:
            status = self._row_status(row)
            number = str(row.get("number") or "")
            if status and number:
                result[number] = status
        return result

    def test_connection(self) -> tuple[bool, str]:
        if not self.base or not self.channel.credential("api_key"):
            return False, _("Enter the SMS API address and key.")
        try:
            balance = self.balance()
        except ConnectError as exc:
            return False, str(exc)
        except Exception:  # noqa: BLE001
            return False, _("The SMS server could not be reached. Check the API address.")
        return True, _("Connected. Balance: %(balance)s") % {"balance": balance}
