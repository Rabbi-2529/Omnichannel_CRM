"""Who is calling /api/v1/: an API key (Authorization: Bearer <key>), and what it may do.

- Authentication: the key must exist, not be revoked or expired. Wrong keys are counted per IP
  address; too many in a minute and that address is refused for a while (no guessing).
- Access: the company must be usable (trial / active), its plan must include the API, and the key
  must have the scope the endpoint needs (and the plan the feature behind it, e.g. sales for deals).
- Rate limit: requests per key per minute (API_RATE_LIMIT, default 120/min); 429 + Retry-After.
"""

from __future__ import annotations

import datetime as dt

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.translation import gettext as _
from rest_framework import exceptions, permissions, throttling
from rest_framework.authentication import BaseAuthentication, get_authorization_header

from apps.core.utils import get_client_ip

from . import keys
from .catalog import SCOPE_FEATURES
from .models import ApiKey

FAILED_LIMIT = 20  # wrong keys per IP address per minute
FAILED_WINDOW = 60


class ApiCaller:
    """request.user for API calls: no person, the company of the key."""

    is_authenticated = True
    is_anonymous = False
    is_active = True

    def __init__(self, key: ApiKey):
        self.key = key
        self.company = key.company
        self.pk = None

    def __str__(self) -> str:
        return f"API key {self.key.prefix}"


def client_ip(request) -> str:
    # Behind Nginx every request comes from 127.0.0.1: the real address is in X-Forwarded-For.
    return get_client_ip(request) or ""


def _failed_key(ip: str) -> str:
    return f"api:badkey:{ip}"


class ApiKeyAuthentication(BaseAuthentication):
    keyword = b"bearer"

    def authenticate(self, request):
        raw = self._raw_key(request)
        if raw is None:
            return None
        ip = client_ip(request)
        if (cache.get(_failed_key(ip)) or 0) >= FAILED_LIMIT:
            raise exceptions.Throttled(
                wait=FAILED_WINDOW, detail=_("Too many wrong API keys. Wait a minute.")
            )
        prefix = keys.split(raw)
        key = (
            ApiKey.objects.select_related("company", "company__plan").filter(prefix=prefix).first()
            if prefix
            else None
        )
        if key is None or not keys.matches(raw, key.key_hash):
            self._count_failure(ip)
            raise exceptions.AuthenticationFailed(_("This API key is not valid."))
        if key.revoked_at is not None:
            raise exceptions.AuthenticationFailed(_("This API key was revoked."))
        if key.expires_at is not None and key.expires_at <= timezone.now():
            raise exceptions.AuthenticationFailed(_("This API key has expired."))
        self._mark_used(key, ip)
        return ApiCaller(key), key

    def authenticate_header(self, request):
        return 'Bearer realm="api"'

    def _raw_key(self, request) -> str | None:
        header = get_authorization_header(request).split()
        if header and header[0].lower() == self.keyword:
            if len(header) != 2:
                raise exceptions.AuthenticationFailed(_("Send the key as: Authorization: Bearer <key>"))
            return header[1].decode(errors="replace")
        alt = request.META.get("HTTP_X_API_KEY")
        return alt or None

    def _count_failure(self, ip: str) -> None:
        name = _failed_key(ip)
        if cache.add(name, 1, FAILED_WINDOW):
            return
        try:
            cache.incr(name)
        except ValueError:
            cache.set(name, 1, FAILED_WINDOW)

    def _mark_used(self, key: ApiKey, ip: str) -> None:
        now = timezone.now()
        if key.last_used_at and now - key.last_used_at < dt.timedelta(minutes=1) and key.last_used_ip == ip:
            return  # one write a minute is enough
        ApiKey.objects.filter(pk=key.pk).update(last_used_at=now, last_used_ip=ip or None)


class ApiAccess(permissions.BasePermission):
    """The company and plan allow the API, and the key has the endpoint's scope.

    Views say what they need with `scopes = {"list": "contacts:read", ...}` (per action) or
    `scope = "contacts:read"`."""

    def has_permission(self, request, view) -> bool:
        key = request.auth
        if not isinstance(key, ApiKey):
            raise exceptions.NotAuthenticated(_("Send an API key: Authorization: Bearer <key>"))
        company = key.company
        if company.status not in company.LOGIN_STATUSES:
            raise CompanyBlocked()
        if not company.has_feature("api"):
            raise NotInPlan(_("Your plan does not include the API. Upgrade it in Settings → Billing."))
        wanted = self.scopes_for(request, view)
        if wanted:
            held = [scope for scope in wanted if key.has_scope(scope)]
            if not held:
                raise MissingScope(" or ".join(wanted))
            feature = SCOPE_FEATURES.get(held[0])
            if feature and not company.has_feature(feature):
                raise NotInPlan(_("Your plan does not include this part of the CRM."))
        return True

    @staticmethod
    def scopes_for(request, view) -> tuple[str, ...]:
        """The scopes that let this request through (any one of them is enough)."""
        per_action = getattr(view, "scopes", None) or {}
        action = getattr(view, "action", None) or request.method.lower()
        scope = per_action.get(action) or getattr(view, "scope", "")
        if not scope:
            return ()
        return (scope,) if isinstance(scope, str) else tuple(scope)


class CompanyBlocked(exceptions.PermissionDenied):
    default_code = "company_inactive"
    default_detail = _("This company cannot use the CRM now (its subscription ended or it is suspended).")


class NotInPlan(exceptions.PermissionDenied):
    default_code = "not_in_plan"


class MissingScope(exceptions.PermissionDenied):
    default_code = "missing_scope"

    def __init__(self, scope: str):
        super().__init__(_("This API key does not have the scope %(scope)s.") % {"scope": scope})


class KeyRateThrottle(throttling.SimpleRateThrottle):
    """Requests per key (not per IP: one company's servers may share addresses with others)."""

    scope = "api_key"

    def get_rate(self):
        return getattr(settings, "API_RATE_LIMIT", "120/min")

    def get_cache_key(self, request, view):
        key = request.auth
        if not isinstance(key, ApiKey):
            return None
        return self.cache_format % {"scope": self.scope, "ident": key.pk}

    def allow_request(self, request, view):
        allowed = super().allow_request(request, view)
        if getattr(self, "key", None) is not None:
            remaining = max(self.num_requests - len(self.history), 0) if allowed else 0
            request.rate_limit = (self.num_requests, remaining)
        return allowed
