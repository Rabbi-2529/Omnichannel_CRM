"""Small fixed-window counters in the cache, for endpoints that must not be hammered.

    if ratelimit.over("webhook-bad", ip, limit=30, window=60):
        return HttpResponse(status=429)
    ...
    ratelimit.hit("webhook-bad", ip, window=60)   # count only what should be limited (e.g. failures)

Counts live in the shared cache (Redis), so every app process sees the same numbers.
"""

import time

from django.core.cache import cache
from django.http import HttpResponse


def _key(scope: str, ident: str, window: int) -> str:
    return f"rl:{scope}:{ident}:{int(time.time() // window)}"


def count(scope: str, ident: str, window: int) -> int:
    return int(cache.get(_key(scope, ident, window)) or 0)


def hit(scope: str, ident: str, window: int) -> int:
    """One more; returns the count in this window."""
    key = _key(scope, ident, window)
    if cache.add(key, 1, window + 5):
        return 1
    try:
        return cache.incr(key)
    except ValueError:  # expired between add and incr
        cache.add(key, 1, window + 5)
        return 1


def over(scope: str, ident: str, *, limit: int, window: int) -> bool:
    return count(scope, ident, window) >= limit


def take(scope: str, ident: str, *, limit: int, window: int) -> bool:
    """Count this call; True while it is within the limit."""
    return hit(scope, ident, window) <= limit


def too_many(window: int) -> HttpResponse:
    response = HttpResponse("Too many requests", status=429, content_type="text/plain")
    response["Retry-After"] = str(window)
    return response


FAILED = (400, 401, 403, 404)


def limit_failures(scope: str, *, limit: int = 30, window: int = 60, per: str = ""):
    """For public endpoints anyone can call (provider webhooks, payment returns, unsubscribe links):
    an address whose calls keep failing (bad signature, unknown id: 400/401/403/404) gets 429 for
    the rest of the window. Calls that work are never slowed down.

    `per`: count per value of this URL argument too. For a provider that calls many companies from the
    same addresses: one company's wrong setup must not shut the provider out for the others."""
    from functools import wraps

    from django.http import Http404

    from .utils import get_client_ip

    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            who = get_client_ip(request) or "?"
            if per:
                who = f"{who}:{kwargs[per]}"
            if over(scope, who, limit=limit, window=window):
                return too_many(window)
            try:
                response = view(request, *args, **kwargs)
            except Http404:
                hit(scope, who, window)
                raise
            if response.status_code in FAILED:
                hit(scope, who, window)
            return response

        return wrapped

    return decorator
