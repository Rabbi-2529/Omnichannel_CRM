"""Settings → API keys and Settings → Webhooks (permission settings.api, plan feature "api")."""

import datetime as dt
import json

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.company_admin.views import render_settings
from apps.core import audit
from apps.core.access import company_required, feature_required
from apps.core.realtime import push_to_company
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm

from . import keys, webhooks
from .catalog import EVENTS, SCOPES, grouped
from .forms import ApiKeyForm, WebhookForm, event_choices, scope_choices
from .models import ApiKey, WebhookDelivery, WebhookEndpoint, new_webhook_secret

PERM = "settings.api"
MAX_ACTIVE_KEYS = 25
MAX_ENDPOINTS = 10
DELIVERIES_PER_PAGE = 25


def _no_store(response):
    response["Cache-Control"] = "no-store"
    return response


def _groups(catalog: dict, allowed: list[tuple[str, str]]):
    codes = {code for code, _label in allowed}
    return [(group, [item for item in items if item[0] in codes]) for group, items in grouped(catalog)]


# --- API keys -------------------------------------------------------------------------------------
@company_required
@require_perm(PERM)
@feature_required("api")
def api_keys(request):
    form = ApiKeyForm(request.POST or None, company=request.company)
    created = None
    if request.method == "POST" and form.is_valid():
        active = ApiKey.objects.for_company(request.company).filter(revoked_at__isnull=True).count()
        if active >= MAX_ACTIVE_KEYS:
            messages.error(
                request,
                _("A company can have %(count)s keys. Revoke one first.") % {"count": MAX_ACTIVE_KEYS},
            )
            return redirect("app:settings_api")
        full_key, prefix, digest = keys.new_key()
        days = form.cleaned_data["expires"]
        with transaction.atomic():
            key = ApiKey.objects.create(
                company=request.company,
                name=form.cleaned_data["name"].strip(),
                prefix=prefix,
                key_hash=digest,
                scopes=[code for code in SCOPES if code in form.cleaned_data["scopes"]],
                created_by=request.user,
                expires_at=timezone.now() + dt.timedelta(days=int(days)) if days else None,
            )
            audit.log(
                "api.key_created", request=request, obj=key, changes={"name": key.name, "scopes": key.scopes}
            )
        push_to_company(request.company.pk, "api.keys", {"id": str(key.public_id)})
        created = {"key": key, "secret": full_key}
        form = ApiKeyForm(company=request.company)
    elif request.method == "POST":
        messages.error(request, _("Check the key's details below."))
    api_keys_list = list(ApiKey.objects.for_company(request.company).select_related("created_by"))
    labels = {code: label for code, (_group, label) in SCOPES.items()}
    for key in api_keys_list:
        key.scope_rows = [(code, labels.get(code, code)) for code in key.scopes]
    response = render_settings(
        request,
        "api/keys.html",
        {
            "keys": api_keys_list,
            "form": form,
            "created": created,
            "scope_groups": _groups(SCOPES, scope_choices(request.company)),
            "open_form": request.method == "POST" and created is None,
        },
    )
    return _no_store(response)


@company_required
@require_perm(PERM)
@feature_required("api")
@require_POST
def api_key_revoke(request, key_id):
    key = get_for_company_or_404(ApiKey, request.company, public_id=key_id)
    if key.revoked_at is None:
        key.revoked_at, key.revoked_by = timezone.now(), request.user
        key.save(update_fields=["revoked_at", "revoked_by", "updated_at"])
        audit.log("api.key_revoked", request=request, obj=key, changes={"name": key.name})
        push_to_company(request.company.pk, "api.keys", {"id": str(key.public_id)})
        messages.success(
            request,
            _("The key “%(name)s” was revoked. Programs using it stop working now.") % {"name": key.name},
        )
    return redirect("app:settings_api")


# --- Webhooks -------------------------------------------------------------------------------------
@company_required
@require_perm(PERM)
@feature_required("api")
def webhook_list(request):
    endpoints = list(WebhookEndpoint.objects.for_company(request.company))
    stats = {}
    since = timezone.now() - dt.timedelta(days=1)
    for row in (
        WebhookDelivery.objects.for_company(request.company)
        .filter(created_at__gte=since)
        .values_list("endpoint_id", "status")
    ):
        counts = stats.setdefault(row[0], {"ok": 0, "failed": 0, "waiting": 0})
        if row[1] == WebhookDelivery.Status.SUCCEEDED:
            counts["ok"] += 1
        elif row[1] == WebhookDelivery.Status.FAILED:
            counts["failed"] += 1
        else:
            counts["waiting"] += 1
    for endpoint in endpoints:
        endpoint.day = stats.get(endpoint.pk, {"ok": 0, "failed": 0, "waiting": 0})
    return render_settings(
        request,
        "api/webhooks.html",
        {"endpoints": endpoints, "can_add": len(endpoints) < MAX_ENDPOINTS, "max_endpoints": MAX_ENDPOINTS},
    )


@company_required
@require_perm(PERM)
@feature_required("api")
def webhook_create(request):
    if WebhookEndpoint.objects.for_company(request.company).count() >= MAX_ENDPOINTS:
        messages.error(request, _("A company can have %(count)s webhooks.") % {"count": MAX_ENDPOINTS})
        return redirect("app:settings_webhooks")
    return _webhook_form(request, None)


@company_required
@require_perm(PERM)
@feature_required("api")
def webhook_edit(request, endpoint_id):
    endpoint = get_for_company_or_404(WebhookEndpoint, request.company, public_id=endpoint_id)
    return _webhook_form(request, endpoint)


def _webhook_form(request, endpoint):
    initial = (
        {"url": endpoint.url, "description": endpoint.description, "events": endpoint.events}
        if endpoint
        else {}
    )
    form = WebhookForm(request.POST or None, company=request.company, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        events = [code for code in EVENTS if code in data["events"]]
        if endpoint is None:
            endpoint = WebhookEndpoint.objects.create(
                company=request.company,
                url=data["url"],
                description=data["description"],
                events=events,
                created_by=request.user,
            )
            audit.log(
                "webhook.created",
                request=request,
                obj=endpoint,
                changes={"url": endpoint.url, "events": events},
            )
            messages.success(request, _("Webhook added. Copy its signing secret below, then send a test."))
        else:
            changes = {
                name: value
                for name, value in (
                    ("url", data["url"]),
                    ("description", data["description"]),
                    ("events", events),
                )
                if getattr(endpoint, name) != value
            }
            if changes:
                for name, value in changes.items():
                    setattr(endpoint, name, value)
                endpoint.save()
                audit.log("webhook.updated", request=request, obj=endpoint, changes=changes)
            messages.success(request, _("Webhook saved."))
        webhooks.endpoints_changed(request.company.pk)
        return redirect("app:settings_webhook", endpoint.public_id)
    return render_settings(
        request,
        "api/webhook_form.html",
        {
            "form": form,
            "endpoint": endpoint,
            "event_groups": _groups(EVENTS, event_choices(request.company)),
            "chosen": set(form["events"].value() or []),
        },
    )


@company_required
@require_perm(PERM)
@feature_required("api")
def webhook_detail(request, endpoint_id):
    endpoint = get_for_company_or_404(WebhookEndpoint, request.company, public_id=endpoint_id)
    deliveries = WebhookDelivery.objects.filter(endpoint=endpoint)
    status = request.GET.get("status", "")
    if status in WebhookDelivery.Status.values:
        deliveries = deliveries.filter(status=status)
    page = Paginator(deliveries, DELIVERIES_PER_PAGE).get_page(request.GET.get("page"))
    response = render_settings(
        request,
        "api/webhook.html",
        {
            "endpoint": endpoint,
            "page": page,
            "status": status,
            "statuses": WebhookDelivery.Status.choices,
            "events": [(code, EVENTS[code][1]) for code in endpoint.events if code in EVENTS],
        },
    )
    return _no_store(response)


@company_required
@require_perm(PERM)
@feature_required("api")
@require_POST
def webhook_secret(request, endpoint_id):
    """Show the signing secret (HTMX), or make a new one (rotate=1)."""
    endpoint = get_for_company_or_404(WebhookEndpoint, request.company, public_id=endpoint_id)
    if request.POST.get("rotate"):
        endpoint.secret = new_webhook_secret()
        endpoint.save(update_fields=["secret", "updated_at"])
        audit.log("webhook.secret_rotated", request=request, obj=endpoint)
        messages.success(request, _("A new signing secret was made. Update it in your system."))
        return redirect("app:settings_webhook", endpoint.public_id)
    return _no_store(render(request, "api/partials/secret.html", {"endpoint": endpoint, "shown": True}))


@company_required
@require_perm(PERM)
@feature_required("api")
@require_POST
def webhook_toggle(request, endpoint_id):
    endpoint = get_for_company_or_404(WebhookEndpoint, request.company, public_id=endpoint_id)
    endpoint.is_active = not endpoint.is_active
    fields = ["is_active", "updated_at"]
    if endpoint.is_active:
        endpoint.failure_streak, endpoint.disabled_reason = 0, ""
        fields += ["failure_streak", "disabled_reason"]
    endpoint.save(update_fields=fields)
    audit.log("webhook.enabled" if endpoint.is_active else "webhook.paused", request=request, obj=endpoint)
    webhooks.endpoints_changed(request.company.pk)
    if endpoint.is_active:
        messages.success(request, _("Webhook turned on."))
    else:
        messages.success(request, _("Webhook turned off. Nothing is sent to it until you turn it on."))
    return redirect("app:settings_webhook", endpoint.public_id)


@company_required
@require_perm(PERM)
@feature_required("api")
@require_POST
def webhook_test(request, endpoint_id):
    endpoint = get_for_company_or_404(WebhookEndpoint, request.company, public_id=endpoint_id)
    webhooks.send_test(endpoint, by=request.user)
    messages.success(request, _("Test event sent. Its result shows in the log below in a moment."))
    return redirect("app:settings_webhook", endpoint.public_id)


@company_required
@require_perm(PERM)
@feature_required("api")
@require_POST
def webhook_delete(request, endpoint_id):
    endpoint = get_for_company_or_404(WebhookEndpoint, request.company, public_id=endpoint_id)
    audit.log("webhook.deleted", request=request, obj=endpoint, changes={"url": endpoint.url})
    endpoint.delete()
    webhooks.endpoints_changed(request.company.pk)
    messages.success(request, _("Webhook deleted."))
    return redirect("app:settings_webhooks")


@company_required
@require_perm(PERM)
@feature_required("api")
def delivery_detail(request, delivery_id):
    delivery = get_for_company_or_404(
        WebhookDelivery.objects.select_related("endpoint"), request.company, public_id=delivery_id
    )
    return _no_store(
        render(
            request,
            "api/partials/delivery.html",
            {
                "delivery": delivery,
                "body": _pretty(delivery.payload),
                "answer": _pretty_text(delivery.response_body),
            },
        )
    )


def _pretty(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def _pretty_text(text: str) -> str:
    """The endpoint's answer, laid out when it is JSON (it may be cut short, then it is shown as is)."""
    try:
        return _pretty(json.loads(text))
    except ValueError:
        return text


@company_required
@require_perm(PERM)
@feature_required("api")
@require_POST
def delivery_resend(request, delivery_id):
    delivery = get_for_company_or_404(
        WebhookDelivery.objects.select_related("endpoint"), request.company, public_id=delivery_id
    )
    webhooks.resend(delivery)
    audit.log("webhook.resent", request=request, obj=delivery.endpoint, changes={"event": delivery.event})
    messages.success(request, _("Sent again. The new attempt shows at the top of the log."))
    return redirect("app:settings_webhook", delivery.endpoint.public_id)
