"""What every payment gateway does. The rule: never trust what the browser or a callback says.
A payment counts only after the gateway's own API confirms it, for our reference and the exact amount."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.urls import reverse

SUCCEEDED, PENDING, FAILED, CANCELLED = "succeeded", "pending", "failed", "cancelled"


class GatewayError(Exception):
    """The gateway could not be reached or refused. The text can be shown to the payer."""


@dataclass
class Started:
    redirect_url: str
    gateway_ref: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class Verified:
    status: str  # succeeded / pending / failed / cancelled
    transaction_id: str = ""
    method: str = ""
    error: str = ""
    raw: dict = field(default_factory=dict)


def same_amount(value, expected: Decimal) -> bool:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01")) == expected
    except (InvalidOperation, TypeError, ValueError):
        return False


def absolute(name: str, query: str = "") -> str:
    return f"{settings.SITE_URL}{reverse(name)}{query}"


class Gateway:
    code = ""
    label = ""

    def __init__(self, row):
        self.row = row  # PlatformSettings with secrets decrypted

    @classmethod
    def is_ready(cls, row) -> bool:
        raise NotImplementedError

    def start(self, payment, invoice) -> Started:
        raise NotImplementedError

    def check(self, payment) -> Verified:
        """Ask the gateway what happened to this payment (used by the 5-minute check)."""
        raise NotImplementedError
