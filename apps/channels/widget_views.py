"""Public pages of the website chat widget.

/widget/<key>.js          the snippet websites include: draws an iframe with the chat
/widget/<key>/            the chat itself (inside the iframe; may be framed only by the
                          widget's allowed websites: CSP frame-ancestors)
/widget/<key>/upload/     a visitor sends a file (visitor token in the X-Widget-Token header)
/widget/f/<signed>/       a file of the visitor's chat (signed link, 30 days)
"""

import json

from django.conf import settings
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.utils import translation
from django.utils.translation import gettext as _
from django.views.decorators.cache import cache_control, never_cache
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from apps.core import filetypes
from apps.core.files import private_file_response

from . import widget as widget_services
from .models import ChannelAccount, WebWidget

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
ALLOWED_UPLOAD_PREFIXES = ("image/", "audio/", "video/", "application/pdf", "text/plain")
ALLOWED_UPLOAD_TYPES = {
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/zip",
}


def _live_widget(key: str) -> WebWidget:
    widget = get_object_or_404(WebWidget.objects.select_related("company", "channel_account"), key=key)
    if (
        widget.channel_account.status == ChannelAccount.Status.DISABLED
        or widget.company.status not in ("trial", "active")
        or not widget.company.has_feature("website_chat")
    ):
        raise Http404
    return widget


def _language(widget: WebWidget, request) -> str:
    if widget.language:
        return widget.language
    return translation.get_language_from_request(request) or settings.LANGUAGE_CODE


@require_GET
@cache_control(public=True, max_age=300)
def loader(request, key):
    widget = _live_widget(key)
    config = {
        "frame": request.build_absolute_uri(f"/widget/{widget.key}/"),
        "origin": request.build_absolute_uri("/").rstrip("/"),
        "color": widget.color,
        "position": widget.position,
        "label": widget.title,
    }
    script = render_to_string("widget/loader.js", {"config": json.dumps(config)})
    response = HttpResponse(script, content_type="application/javascript; charset=utf-8")
    response["Access-Control-Allow-Origin"] = "*"
    return response


@require_GET
@never_cache
@xframe_options_exempt
def frame(request, key):
    widget = _live_widget(key)
    with translation.override(_language(widget, request)):
        config = {
            "key": widget.key,
            "socket": f"/ws/widget/{widget.key}/",
            "upload": f"/widget/{widget.key}/upload/",
            "language": translation.get_language(),
            "title": widget.title,
            "greeting": widget.greeting,
            "offline": widget.offline_message,
            "launcher": widget.launcher_text,
            "position": widget.position,
            "prechatEnabled": widget.prechat_enabled,
            "prechat": widget.prechat(),
            "maxMb": MAX_UPLOAD_BYTES // (1024 * 1024),
            "t": {
                "open": _("Open the chat"),
                "close": _("Close the chat"),
                "online": _("We are online"),
                "placeholder": _("Write a message…"),
                "send": _("Send"),
                "attach": _("Send a file"),
                "start": _("Start the chat"),
                "name": _("Your name"),
                "email": _("Email"),
                "mobile": _("Mobile"),
                "message": _("Your message"),
                "optional": _("optional"),
                "prechatIntro": _("Tell us who you are, so we can answer you even if you leave."),
                "sending": _("Sending…"),
                "failed": _("Not sent. Tap to try again."),
                "seen": _("Seen"),
                "typing": _("%(name)s is typing…"),
                "closed": _("This chat was closed. Write again any time."),
                "tooBig": _("The file is too big (%(mb)s MB at most).")
                % {"mb": MAX_UPLOAD_BYTES // (1024 * 1024)},
                "fileType": _("This kind of file cannot be sent."),
                "connecting": _("Connecting…"),
                "you": _("You"),
                "newMessage": _("New message"),
                "required": _("Please fill this in."),
            },
        }
        response = render(request, "widget/frame.html", {"widget": widget, "config": config})
    domains = [d.strip() for d in widget.allowed_domains or [] if d.strip()]
    # The page's Content-Security-Policy (apps/core/csp.py), with the websites that may show it.
    if domains:
        sources = " ".join(f"https://{d} https://*.{d} http://{d} http://*.{d}" for d in domains)
        response.csp_frame_ancestors = f"'self' {sources}"
    else:
        response.csp_frame_ancestors = "*"
    return response


@csrf_exempt  # no cookies are used: the visitor proves who they are with their token
@require_POST
def upload(request, key):
    widget = _live_widget(key)
    visitor = widget_services.find_visitor(widget, request.headers.get("X-Widget-Token", ""))
    if visitor is None:
        return JsonResponse({"error": "unknown_visitor"}, status=403)
    if widget_services.needs_prechat(visitor):
        return JsonResponse({"error": "prechat_required"}, status=400)
    upload = request.FILES.get("file")
    if upload is None or upload.size == 0:
        return JsonResponse({"error": "no_file"}, status=400)
    if upload.size > MAX_UPLOAD_BYTES:
        return JsonResponse({"error": "too_big"}, status=400)
    mime = filetypes.of_upload(upload)  # from the file's bytes: what the visitor's browser says is ignored
    if not (mime.startswith(ALLOWED_UPLOAD_PREFIXES) or mime in ALLOWED_UPLOAD_TYPES) or filetypes.is_blocked(
        mime
    ):
        return JsonResponse({"error": "file_type"}, status=400)
    visitor.widget = widget
    message = widget_services.visitor_says(
        visitor,
        text=request.POST.get("text", "").strip()[:5000],
        client_id=request.POST.get("client_id", "")[:64],
        files=[(upload.name[-120:], mime, upload.read())],
    )
    if message is None:
        return JsonResponse({"ok": True, "duplicate": True})
    return JsonResponse({"ok": True, "message": widget_services.serialize(message, visitor)})


@require_GET
def visitor_file(request, signed):
    from apps.inbox.models import Attachment

    found = widget_services.read_signed_file(signed)
    if found is None:
        raise Http404
    attachment_id, visitor_id = found
    attachment = get_object_or_404(
        Attachment.objects.select_related("message__conversation"),
        pk=attachment_id,
        message__conversation__visitor_id=visitor_id,
    )
    if not attachment.file or attachment.message.kind == "note":
        raise Http404
    inline = (
        attachment.mime_type.startswith(("image/", "audio/", "video/"))
        and attachment.mime_type != "image/svg+xml"
    )
    return private_file_response(
        attachment.file,
        as_attachment=not inline,
        filename=attachment.original_name,
        content_type=attachment.mime_type or "application/octet-stream",
        cache_control="private, max-age=86400",
    )
