"""Content-Security-Policy for every page, and the endpoint browsers report violations to.

Scripts run only from our own address, or inline with this request's nonce:

    <script nonce="{{ csp_nonce }}">…</script>

No inline event handlers (onclick=…): use data attributes and a listener in static/js/app.js
(data-autosubmit, data-print, data-copy). tests/test_security.py checks every template for this.

'unsafe-eval' stays in script-src because Alpine.js evaluates its x-… expressions. That is a known
gap: injected HTML could carry an Alpine expression. Templates escape all user text and incoming
email HTML is cleaned with nh3 and shown in a sandboxed frame, so this cannot be reached today.

A view that needs another frame-ancestors (the chat widget) sets `response.csp_frame_ancestors`;
a view that sets the header itself (the email viewer) is left alone.

Settings: CSP_ENABLED (default True), CSP_REPORT_ONLY (default False: enforce).
"""

import json
import logging
import secrets
from urllib.parse import urlsplit

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import ratelimit
from .utils import get_client_ip

logger = logging.getLogger("apps.security.csp")

REPORT_PATH = "/csp-report/"
RECENT_KEY = "csp:recent"
RECENT_KEEP = 50


def _origin(url: str) -> str:
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""


def form_targets() -> list[str]:
    """Where a form may send the browser: our own pages and the payment gateways' pages (a payment
    starts with a form here that is redirected to the gateway)."""
    found = ["'self'"]
    for name in ("BKASH_SANDBOX_URL", "BKASH_LIVE_URL", "SSLCOMMERZ_SANDBOX_URL", "SSLCOMMERZ_LIVE_URL"):
        origin = _origin(getattr(settings, name, ""))
        if origin and origin not in found:
            found.append(origin)
    found += list(getattr(settings, "CSP_FORM_ACTION_EXTRA", []))
    return found


def policy(request, *, nonce: str, frame_ancestors: str = "'none'") -> str:
    host = request.get_host()
    socket = f"wss://{host}" if request.is_secure() else f"ws://{host} wss://{host}"
    rules = {
        "default-src": "'self'",
        "script-src": f"'self' 'nonce-{nonce}' 'unsafe-eval'",
        "style-src": "'self' 'unsafe-inline'",
        "img-src": "'self' data: blob: https:",
        "font-src": "'self' data:",
        "media-src": "'self' blob:",
        "connect-src": f"'self' {socket}",
        "frame-src": "'self'",
        "frame-ancestors": frame_ancestors,
        "form-action": " ".join(form_targets()),
        "base-uri": "'self'",
        "object-src": "'none'",
        "report-uri": REPORT_PATH,
    }
    return "; ".join(f"{name} {value}" for name, value in rules.items())


PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"


class ContentSecurityPolicyMiddleware:
    """Gives each request a nonce (request.csp_nonce) and every HTML answer the policy."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = secrets.token_urlsafe(16)
        response = self.get_response(request)
        if not getattr(settings, "CSP_ENABLED", True):
            return response
        response.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
        if "text/html" not in response.get("Content-Type", ""):
            return response
        if "Content-Security-Policy" in response or "Content-Security-Policy-Report-Only" in response:
            return response
        header = (
            "Content-Security-Policy-Report-Only"
            if getattr(settings, "CSP_REPORT_ONLY", False)
            else "Content-Security-Policy"
        )
        response[header] = policy(
            request,
            nonce=request.csp_nonce,
            frame_ancestors=getattr(response, "csp_frame_ancestors", "'none'"),
        )
        return response


def nonce(request) -> dict:
    """Context processor: {{ csp_nonce }} in every template."""
    return {"csp_nonce": getattr(request, "csp_nonce", "")}


@csrf_exempt  # browsers send these on their own, without a form token
@require_POST
def report(request):
    """Logs what the policy blocked (a page that broke, or an attack). Kept short and rate-limited;
    the latest are shown on the root System page."""
    ip = get_client_ip(request) or "?"
    if not ratelimit.take("csp-report", ip, limit=20, window=60):
        return HttpResponse(status=204)
    try:
        data = json.loads(request.body[:20000] or b"{}")
    except (ValueError, UnicodeDecodeError):
        return HttpResponse(status=204)
    body = data.get("csp-report") if isinstance(data, dict) else None
    if not isinstance(body, dict):
        return HttpResponse(status=204)
    entry = {
        "page": urlsplit(str(body.get("document-uri", ""))).path[:200],
        "directive": str(body.get("effective-directive") or body.get("violated-directive") or "")[:80],
        "blocked": str(body.get("blocked-uri", ""))[:200],
        "source": f"{str(body.get('source-file', ''))[:200]}:{body.get('line-number', '')}",
    }
    logger.warning("CSP blocked %(directive)s %(blocked)s on %(page)s (%(source)s)", entry)
    recent = cache.get(RECENT_KEY) or []
    cache.set(RECENT_KEY, ([entry] + recent)[:RECENT_KEEP], 60 * 60 * 24 * 7)
    return HttpResponse(status=204)


def recent() -> list[dict]:
    return cache.get(RECENT_KEY) or []
