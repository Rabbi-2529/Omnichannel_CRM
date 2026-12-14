"""Online payment gateways root can turn on in Settings: bKash and SSLCommerz."""

from __future__ import annotations

from apps.core import platform

from .base import GatewayError, Started, Verified
from .bkash import BkashGateway
from .sslcommerz import SslcommerzGateway

GATEWAYS = {gateway.code: gateway for gateway in (BkashGateway, SslcommerzGateway)}

__all__ = ["GATEWAYS", "GatewayError", "Started", "Verified", "available", "get"]


def available() -> list:
    """Gateways a company can pay with now (turned on and filled in by root)."""
    row = platform.load()
    return [gateway(row) for gateway in GATEWAYS.values() if gateway.is_ready(row)]


def get(code: str, *, ready_only: bool = True):
    """One gateway with the saved credentials. ready_only=False: also when turned off since
    (a payment started before still has to be checked)."""
    cls = GATEWAYS.get(code)
    if cls is None:
        return None
    row = platform.load()
    if ready_only and not cls.is_ready(row):
        return None
    return cls(row)
