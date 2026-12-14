from django.conf import settings


def get_client_ip(request) -> str | None:
    """The visitor's IP. Behind Nginx (PROXY_COUNT > 0) it is read from X-Forwarded-For."""
    if request is None:
        return None
    proxies = getattr(settings, "PROXY_COUNT", 0)
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if proxies and forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if len(parts) >= proxies:
            return parts[-proxies]
    return request.META.get("REMOTE_ADDR") or None


def get_scope_ip(scope) -> str | None:
    """The same for a WebSocket (ASGI scope): X-Forwarded-For behind Nginx, else the peer address."""
    proxies = getattr(settings, "PROXY_COUNT", 0)
    if proxies:
        headers = dict(scope.get("headers") or [])
        forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1")
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if len(parts) >= proxies:
            return parts[-proxies]
    client = scope.get("client") or None
    return client[0] if client else None


def get_user_agent(request) -> str:
    if request is None:
        return ""
    return (request.META.get("HTTP_USER_AGENT") or "")[:255]
