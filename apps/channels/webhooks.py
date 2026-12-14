"""Incoming webhooks. Each checks the provider's signature / secret, saves the raw call and answers
at once (well under a second); the "inbound" queue does the rest.

    /webhooks/meta/                     WhatsApp, Messenger, Instagram (signed with the Meta app secret)
    /webhooks/telegram/<channel id>/    Telegram (secret token header set when the bot was connected)
"""

import hashlib
import hmac
import json

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from apps.core.ratelimit import limit_failures

from .models import ChannelAccount
from .services import store_webhook


def _json(request):
    try:
        data = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def meta_signature_ok(body: bytes, header: str) -> bool:
    secret = settings.META_APP_SECRET
    if not secret or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header.split("=", 1)[1])


@csrf_exempt
@limit_failures("webhook-meta")
@require_http_methods(["GET", "POST"])
def meta(request):
    if request.method == "GET":  # Meta checks the URL once when it is saved in the app
        token = request.GET.get("hub.verify_token", "")
        if (
            request.GET.get("hub.mode") == "subscribe"
            and settings.META_VERIFY_TOKEN
            and constant_time_compare(token, settings.META_VERIFY_TOKEN)
        ):
            return HttpResponse(request.GET.get("hub.challenge", ""), content_type="text/plain")
        return HttpResponseForbidden("verify token mismatch")
    if not meta_signature_ok(request.body, request.headers.get("X-Hub-Signature-256", "")):
        return HttpResponseForbidden("bad signature")
    payload = _json(request)
    if payload is None:
        return HttpResponseBadRequest("not json")
    store_webhook(
        "meta",
        payload,
        headers={"object": payload.get("object", "")},
        event_id="sha256:" + hashlib.sha256(request.body).hexdigest(),  # Meta re-sends the same body
    )
    return HttpResponse("EVENT_RECEIVED", content_type="text/plain")


@csrf_exempt
@limit_failures("webhook-telegram")
@require_POST
def telegram(request, channel_id):
    channel = get_object_or_404(ChannelAccount, public_id=channel_id, type=ChannelAccount.Type.TELEGRAM)
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not constant_time_compare(secret, channel.webhook_secret):
        return HttpResponseForbidden("bad secret")
    if channel.status == ChannelAccount.Status.DISABLED:
        return JsonResponse({"ok": True})
    payload = _json(request)
    if payload is None:
        return HttpResponseBadRequest("not json")
    update_id = payload.get("update_id")
    store_webhook(
        "telegram",
        payload,
        event_id=f"tg:{channel.pk}:{update_id}" if update_id is not None else "",
        channel=channel,
    )
    return JsonResponse({"ok": True})
