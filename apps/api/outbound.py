"""Calling the companies' own webhook addresses safely.

A company types the address, so it must never reach the servers' own network (SSRF): only public
addresses, no redirects, and the connection goes to the very IP address that was checked (a name
that resolves to a public address when checked and to 127.0.0.1 a moment later cannot slip through).
AUTOMATION_ALLOW_PRIVATE_WEBHOOKS=True (local testing only) lifts the public-address rule.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlparse, urlunparse

import httpx
from django.conf import settings
from django.utils.translation import gettext as _

from apps.channels import http

TIMEOUT = httpx.Timeout(10.0, connect=5.0)


class AddressRefused(Exception):
    """The text can be shown to the company."""


@dataclass
class Target:
    url: str  # what the request is sent to (the checked IP address when pinned)
    host: str  # the name in the address, for the Host header and the TLS certificate check
    pinned: bool


def allow_private() -> bool:
    return bool(getattr(settings, "AUTOMATION_ALLOW_PRIVATE_WEBHOOKS", False))


def check_url(url: str) -> str:
    """For forms: the address cleaned, or AddressRefused."""
    resolve(url)
    return (url or "").strip()


def resolve(url: str) -> Target:
    parsed = urlparse((url or "").strip())
    if not parsed.hostname:
        raise AddressRefused(_("Enter a full address, like https://example.com/hooks/crm"))
    if allow_private():
        if parsed.scheme not in ("https", "http"):
            raise AddressRefused(_("The address must start with https://"))
        return Target(url=parsed.geturl(), host=parsed.hostname, pinned=False)
    if parsed.scheme != "https":
        raise AddressRefused(_("The address must start with https://"))
    if parsed.username or parsed.password:
        raise AddressRefused(_("Put no user name or password in the address; check our signature instead."))
    port = parsed.port or 443
    try:
        infos = socket.getaddrinfo(parsed.hostname, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as exc:
        raise AddressRefused(_("This address cannot be found.")) from exc
    addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addresses or any(not a.is_global for a in addresses):
        raise AddressRefused(_("The address is not on the public internet."))
    chosen = addresses[0]
    host_part = f"[{chosen}]" if chosen.version == 6 else str(chosen)
    netloc = f"{host_part}:{parsed.port}" if parsed.port else host_part
    pinned = urlunparse(parsed._replace(netloc=netloc))
    return Target(url=pinned, host=parsed.hostname, pinned=True)


def post(url: str, body: bytes, headers: dict) -> httpx.Response:
    """POST to a checked address. Raises AddressRefused or an httpx error."""
    target = resolve(url)
    headers = dict(headers)
    extensions = {}
    if target.pinned:
        parsed = urlparse(url.strip())
        headers["Host"] = parsed.netloc.rsplit("@", 1)[-1]
        extensions["sni_hostname"] = target.host  # the certificate is checked against the name
    with http.client(follow_redirects=False, timeout=TIMEOUT) as client:
        return client.post(target.url, content=body, headers=headers, extensions=extensions)
