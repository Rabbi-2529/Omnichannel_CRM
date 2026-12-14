"""Every API error has the same shape:

{"error": {"code": "not_found", "message": "...", "fields": {"mobile": ["..."]}}}
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import set_rollback

CODES = {
    status.HTTP_400_BAD_REQUEST: "invalid",
    status.HTTP_401_UNAUTHORIZED: "unauthorized",
    status.HTTP_403_FORBIDDEN: "forbidden",
    status.HTTP_404_NOT_FOUND: "not_found",
    status.HTTP_405_METHOD_NOT_ALLOWED: "method_not_allowed",
    status.HTTP_406_NOT_ACCEPTABLE: "not_acceptable",
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: "unsupported_media_type",
    status.HTTP_429_TOO_MANY_REQUESTS: "rate_limited",
}


class ApiError(exceptions.APIException):
    """An error with our own code, e.g. ApiError(409, "contact_exists", "...", extra={...})."""

    def __init__(self, status_code: int, code: str, message: str, *, extra: dict | None = None):
        super().__init__(detail=message, code=code)
        self.status_code = status_code
        self.code = code
        self.extra = extra or {}


def error(status_code: int, code: str, message: str, **extra) -> Response:
    return Response({"error": {"code": code, "message": message, **extra}}, status=status_code)


def handler(exc, context):
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied()
    if not isinstance(exc, exceptions.APIException):
        return None  # a real bug: Django's 500 page and the error log

    headers = {}
    if getattr(exc, "auth_header", None):
        headers["WWW-Authenticate"] = exc.auth_header
    if getattr(exc, "wait", None):
        headers["Retry-After"] = str(int(exc.wait))

    body: dict = {}
    if isinstance(exc, ApiError):
        body = {"code": exc.code, "message": str(exc.detail), **exc.extra}
    elif isinstance(exc, exceptions.ValidationError):
        detail = exc.detail
        if isinstance(detail, dict):
            fields = {k: [str(m) for m in (v if isinstance(v, list) else [v])] for k, v in detail.items()}
            general = fields.pop("non_field_errors", [])
            message = general[0] if general else "Some fields are not valid."
            body = {"code": "invalid", "message": message, "fields": fields}
        else:
            messages = [str(m) for m in (detail if isinstance(detail, list) else [detail])]
            body = {"code": "invalid", "message": " ".join(messages)}
    else:
        detail = exc.detail
        code = getattr(exc, "default_code", "") if type(exc).__module__.startswith("apps.") else ""
        body = {"code": code or CODES.get(exc.status_code, "error"), "message": str(detail)}
    set_rollback()
    return Response({"error": body}, status=exc.status_code, headers=headers)
