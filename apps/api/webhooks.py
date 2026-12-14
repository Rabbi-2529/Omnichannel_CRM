"""Outgoing webhooks: tell a company's own systems what happened in the CRM.

emit(company_id, event, build) is called where things happen (inbox, CRM, deals, tickets). It costs
one cached lookup when no endpoint listens. When one does, the payload is built after the database
commit, one WebhookDelivery per endpoint is saved, and the outbound queue POSTs it:

    POST <endpoint url>
    Content-Type: application/json
    X-Webhook-Event: message.received
    X-Webhook-Id: <event id, the same for every endpoint and every retry>
    X-Webhook-Signature: t=<unix time>,v1=<hex HMAC-SHA256 of "<t>.<body>" with the endpoint secret>

    {"id": "...", "event": "message.received", "created_at": "...", "data": {...}}

Any 2xx answer is success. Anything else (or no answer in 10 s) is tried again after 1 min, 5 min,
30 min, 2 h, 6 h and 12 h; then the delivery fails. After FAILURES_TO_DISABLE failed deliveries in
a row the endpoint is turned off and the company's admins are told.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import time

import httpx
from django.core.cache import cache
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.core.realtime import push_to_company

from . import outbound
from .catalog import TEST_EVENT
from .models import WebhookDelivery, WebhookEndpoint

log = logging.getLogger(__name__)

RETRY_DELAYS = (60, 300, 1800, 7200, 21600, 43200)  # seconds before attempts 2..7
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
FAILURES_TO_DISABLE = 20
KEEP_DAYS = 30
STUCK_AFTER = dt.timedelta(minutes=5)
CACHE_SECONDS = 60
USER_AGENT = "OmnichannelCRM-Webhooks/1.0"


# --- Who listens ----------------------------------------------------------------------------------
def _cache_key(company_id: int) -> str:
    return f"api:hooks:{company_id}"


def listeners(company_id: int) -> dict[str, list[int]]:
    """{event: [endpoint ids]} of the company's active endpoints (cached for a minute)."""
    found = cache.get(_cache_key(company_id))
    if found is None:
        found = {}
        rows = WebhookEndpoint.objects.filter(company_id=company_id, is_active=True).values_list(
            "pk", "events"
        )
        for pk, events in rows:
            for event in events or []:
                found.setdefault(event, []).append(pk)
        cache.set(_cache_key(company_id), found, CACHE_SECONDS)
    return found


def endpoints_changed(company_id: int) -> None:
    cache.delete(_cache_key(company_id))
    push_to_company(company_id, "api.webhook", {"what": "endpoints"})


# --- Raising events -------------------------------------------------------------------------------
def emit(company_id: int, event: str, build) -> None:
    """Send `event` to the endpoints listening for it. `build()` returns the event's data; it runs
    after the commit (nothing is sent for a change that was rolled back)."""
    if not company_id or not listeners(company_id).get(event):
        return
    transaction.on_commit(lambda: _emit_now(company_id, event, build))


def _emit_now(company_id: int, event: str, build) -> list[WebhookDelivery]:
    endpoint_ids = listeners(company_id).get(event) or []
    endpoints = list(
        WebhookEndpoint.objects.filter(pk__in=endpoint_ids, is_active=True).select_related("company__plan")
    )
    if not endpoints or not _company_may_use(endpoints[0].company):
        return []
    try:
        data = _plain(build())
    except Exception:  # an event must never break what caused it
        log.exception("webhook payload for %s failed", event)
        return []
    return [create_delivery(endpoint, event, data) for endpoint in endpoints]


def _company_may_use(company) -> bool:
    return company.status in company.LOGIN_STATUSES and company.has_feature("api")


def _plain(data) -> dict:
    return json.loads(json.dumps(data, cls=DjangoJSONEncoder))


def create_delivery(endpoint: WebhookEndpoint, event: str, data: dict, *, event_id=None) -> WebhookDelivery:
    """Save a delivery and queue its first attempt (after the commit)."""
    delivery = WebhookDelivery(company_id=endpoint.company_id, endpoint=endpoint, event=event)
    if event_id is not None:
        delivery.event_id = event_id
    delivery.payload = {
        "id": str(delivery.event_id),
        "event": event,
        "created_at": timezone.now().isoformat().replace("+00:00", "Z"),
        "data": data,
    }
    delivery.save()
    from .tasks import send_delivery

    transaction.on_commit(lambda: send_delivery.delay(delivery.pk))
    _changed(delivery)
    return delivery


def send_test(endpoint: WebhookEndpoint, *, by) -> WebhookDelivery:
    data = {
        "message": _("This is a test from %(brand)s. Your endpoint works if it answered 2xx.")
        % {"brand": _brand()},
        "endpoint": str(endpoint.public_id),
        "sent_by": by.full_name if by else "",
    }
    return create_delivery(endpoint, TEST_EVENT, data)


def resend(delivery: WebhookDelivery) -> WebhookDelivery:
    """The same event (same id, so the receiver can see it is a repeat) as a new delivery."""
    return create_delivery(
        delivery.endpoint, delivery.event, delivery.payload.get("data", {}), event_id=delivery.event_id
    )


def _brand() -> str:
    from apps.core.platform import brand_name

    return brand_name()


def _changed(delivery: WebhookDelivery) -> None:
    push_to_company(
        delivery.company_id,
        "api.webhook",
        {"id": str(delivery.endpoint.public_id), "delivery": str(delivery.public_id)},
    )


# --- Signing --------------------------------------------------------------------------------------
def body_of(payload: dict) -> bytes:
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()


def signature(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), str(timestamp).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def verify(secret: str, header: str, body: bytes, *, tolerance: int = 300, now: int | None = None) -> bool:
    """What a receiver does (also used by the tests and the example receiver)."""
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        timestamp = int(parts["t"])
    except (ValueError, KeyError):
        return False
    if abs((now or int(time.time())) - timestamp) > tolerance:
        return False
    expected = signature(secret, timestamp, body).split("v1=", 1)[1]
    return hmac.compare_digest(expected, parts.get("v1", ""))


# --- Sending --------------------------------------------------------------------------------------
def deliver(delivery_id: int) -> str:
    """One attempt. Returns the delivery's status afterwards."""
    now = timezone.now()
    claimed = WebhookDelivery.objects.filter(
        pk=delivery_id, status__in=(WebhookDelivery.Status.PENDING, WebhookDelivery.Status.RETRYING)
    ).update(status=WebhookDelivery.Status.SENDING, attempts=F("attempts") + 1, last_attempt_at=now)
    if not claimed:
        return ""
    delivery = WebhookDelivery.objects.select_related("endpoint", "company__plan").get(pk=delivery_id)
    endpoint = delivery.endpoint
    if not _company_may_use(delivery.company):
        return _finish(
            delivery, ok=False, error=_("The company's plan no longer includes webhooks."), final=True
        )

    body = body_of(delivery.payload)
    timestamp = int(time.time())
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-Webhook-Event": delivery.event,
        "X-Webhook-Id": str(delivery.event_id),
        "X-Webhook-Delivery": str(delivery.public_id),
        "X-Webhook-Attempt": str(delivery.attempts),
        "X-Webhook-Signature": signature(endpoint.secret, timestamp, body),
    }
    started = time.monotonic()
    code, text, error = None, "", ""
    try:
        response = outbound.post(endpoint.url, body, headers)
        code, text = response.status_code, response.text[:1000]
    except outbound.AddressRefused as exc:
        error = str(exc)
    except httpx.TimeoutException:
        error = _("No answer in 10 seconds.")
    except httpx.ConnectError:
        error = _("Could not connect: nothing answered at this address, or it refused us.")
    except httpx.HTTPError as exc:
        error = (_("Could not connect: %(error)s") % {"error": type(exc).__name__})[:300]
    delivery.duration_ms = int((time.monotonic() - started) * 1000)
    delivery.response_code, delivery.response_body = code, text
    ok = code is not None and 200 <= code < 300
    if code is not None and not ok:
        error = _("The endpoint answered %(code)s.") % {"code": code}
    final = ok or delivery.event == TEST_EVENT or delivery.attempts >= MAX_ATTEMPTS
    return _finish(delivery, ok=ok, error=error, final=final)


def _finish(delivery: WebhookDelivery, *, ok: bool, error: str, final: bool) -> str:
    now = timezone.now()
    endpoint = delivery.endpoint
    delivery.error = error[:300]
    if ok:
        delivery.status, delivery.delivered_at, delivery.next_retry_at = (
            WebhookDelivery.Status.SUCCEEDED,
            now,
            None,
        )
    elif final:
        delivery.status, delivery.next_retry_at = WebhookDelivery.Status.FAILED, None
    else:
        delivery.status = WebhookDelivery.Status.RETRYING
        delivery.next_retry_at = now + dt.timedelta(seconds=RETRY_DELAYS[delivery.attempts - 1])
    delivery.save(
        update_fields=[
            "status",
            "delivered_at",
            "next_retry_at",
            "response_code",
            "response_body",
            "error",
            "duration_ms",
            "updated_at",
        ]
    )
    if ok:
        WebhookEndpoint.objects.filter(pk=endpoint.pk).update(failure_streak=0, last_success_at=now)
    elif final and delivery.event != TEST_EVENT:
        WebhookEndpoint.objects.filter(pk=endpoint.pk).update(
            failure_streak=F("failure_streak") + 1, last_failure_at=now
        )
        endpoint.refresh_from_db(fields=["failure_streak", "is_active"])
        if endpoint.is_active and endpoint.failure_streak >= FAILURES_TO_DISABLE:
            disable(endpoint)
    _changed(delivery)
    return delivery.status


def disable(endpoint: WebhookEndpoint) -> None:
    """Too many failures in a row: stop sending and tell the people who manage webhooks."""
    from apps.core import audit
    from apps.inbox.services import users_with_perm
    from apps.notifications.services import notify

    reason = _("Turned off after %(count)s failed deliveries in a row.") % {"count": endpoint.failure_streak}
    WebhookEndpoint.objects.filter(pk=endpoint.pk).update(is_active=False, disabled_reason=reason[:255])
    endpoint.is_active, endpoint.disabled_reason = False, reason
    audit.log("webhook.disabled", obj=endpoint, company=endpoint.company_id, changes={"reason": reason})
    from django.urls import reverse

    link = reverse("app:settings_webhook", args=[endpoint.public_id])
    for user in users_with_perm(endpoint.company_id, "settings.api"):
        notify(
            user,
            title=_("A webhook was turned off"),
            body=_("%(url)s kept failing. Fix it and turn it on again.") % {"url": endpoint.url[:80]},
            link=link,
            kind="webhook",
        )
    endpoints_changed(endpoint.company_id)


# --- Jobs -----------------------------------------------------------------------------------------
def due_deliveries(now=None, limit: int = 500) -> list[int]:
    """Deliveries whose next try is due (and stuck ones), for the every-minute job."""
    now = now or timezone.now()
    WebhookDelivery.objects.filter(
        status=WebhookDelivery.Status.SENDING, last_attempt_at__lt=now - STUCK_AFTER
    ).update(
        status=WebhookDelivery.Status.RETRYING, next_retry_at=now, error=_("The attempt did not finish.")
    )
    WebhookDelivery.objects.filter(status=WebhookDelivery.Status.RETRYING, endpoint__is_active=False).update(
        status=WebhookDelivery.Status.FAILED, next_retry_at=None, error=_("The endpoint is turned off.")
    )
    return list(
        WebhookDelivery.objects.filter(status=WebhookDelivery.Status.RETRYING, next_retry_at__lte=now)
        .order_by("next_retry_at")
        .values_list("pk", flat=True)[:limit]
    )


def purge_old(now=None) -> int:
    now = now or timezone.now()
    deleted, _rows = WebhookDelivery.objects.filter(
        created_at__lt=now - dt.timedelta(days=KEEP_DAYS),
        status__in=(WebhookDelivery.Status.SUCCEEDED, WebhookDelivery.Status.FAILED),
    ).delete()
    return deleted
