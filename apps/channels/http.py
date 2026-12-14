"""One place that makes HTTP calls to providers (sms_server, Meta Graph API, Telegram Bot API).

Tests replace `transport` with an httpx.MockTransport, so no test ever reaches the internet.
"""

import ssl
from functools import cache

import certifi
import httpx

transport: httpx.BaseTransport | None = None
DEFAULT_TIMEOUT = httpx.Timeout(20.0, connect=10.0)


@cache
def tls_context() -> ssl.SSLContext:
    """One certificate store for the whole process (the same one httpx builds by default).

    httpx builds a new one for every Client, and loading the certificates took up to half a second
    in the Phase 12 load test: every SMS of a personal campaign, every Telegram reply and every
    webhook paid it. Sharing one context between threads is safe."""
    return ssl.create_default_context(cafile=certifi.where())


def client(**kwargs) -> httpx.Client:
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT)
    kwargs.setdefault("verify", tls_context())
    kwargs.setdefault("headers", {"User-Agent": "OmnichannelCRM/1.0"})
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.Client(**kwargs)


def is_retryable(exc: Exception) -> bool:
    if isinstance(exc, httpx.TransportError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return False
