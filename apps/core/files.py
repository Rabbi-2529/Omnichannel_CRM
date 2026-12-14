"""Sending a private file (attachments, import error files, data exports) after the view has
checked who may have it.

In production Nginx sends the bytes: the view answers with X-Accel-Redirect pointing at an
`internal` location that maps to PRIVATE_MEDIA_ROOT, so a slow download never holds an app worker
and the folder itself is never reachable from outside (deploy/nginx.conf). Without
PRIVATE_MEDIA_ACCEL_PREFIX (development, tests) Django streams the file itself.

Nginx keeps Content-Type, Content-Disposition and Cache-Control from this answer.
"""

from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse
from django.utils.http import content_disposition_header


def private_file_response(
    field_file,
    *,
    filename: str,
    content_type: str = "application/octet-stream",
    as_attachment: bool = True,
    cache_control: str = "private, max-age=3600",
) -> HttpResponse:
    if not field_file:
        raise Http404
    prefix = getattr(settings, "PRIVATE_MEDIA_ACCEL_PREFIX", "")
    if prefix:
        response = HttpResponse(content_type=content_type)
        response["X-Accel-Redirect"] = prefix.rstrip("/") + "/" + quote(field_file.name.lstrip("/"))
        response["Content-Disposition"] = content_disposition_header(as_attachment, filename)
    else:
        response = FileResponse(
            field_file.open("rb"), as_attachment=as_attachment, filename=filename, content_type=content_type
        )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = cache_control
    return response
