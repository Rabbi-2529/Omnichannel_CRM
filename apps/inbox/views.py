"""The inbox (/app/inbox/): conversation list, the open conversation, the composer and actions.

Pages are server-rendered; the browser updates them live from WebSocket events (static/js/inbox.js):
the list and the open thread fetch only what changed, through the views below, which check that the
user may see the conversation.
"""

from __future__ import annotations

import datetime as dt
import json

from django.conf import settings
from django.contrib import messages as flash
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.models import User
from apps.channels.adapters import get_adapter
from apps.channels.adapters.sms import sms_parts
from apps.channels.models import ChannelAccount, MessageTemplate
from apps.core import filetypes
from apps.core.access import company_required
from apps.core.files import private_file_response
from apps.core.presence import get_presence, scope_key
from apps.crm.models import Contact, Tag
from apps.rbac.decorators import require_perm
from apps.rbac.models import Team

from . import services
from .models import Attachment, CannedResponse, Conversation, Message
from .tasks import deliver_message

PAGE_SIZE = 40
FOLDERS = ("mine", "unassigned", "team", "all")
STATUSES = ("open", "pending", "snoozed", "resolved", "any")
SEE = "inbox.view_assigned"


# --- helpers --------------------------------------------------------------------------------------
def _filters(request) -> dict:
    folder = request.GET.get("folder") or "mine"
    status = request.GET.get("status") or "open"
    return {
        "folder": folder if folder in FOLDERS else "mine",
        "status": status if status in STATUSES else "open",
        "channel": request.GET.get("channel", ""),
        "q": request.GET.get("q", "").strip()[:100],
        "unread": request.GET.get("unread") == "1",
    }


def _list_queryset(request, filters: dict):
    user, company = request.user, request.company
    qs = services.visible_conversations(user, company).select_related(
        "contact", "channel_account", "assigned_to", "team"
    )
    folder = filters["folder"]
    if folder == "mine":
        qs = qs.filter(assigned_to=user)
    elif folder == "unassigned":
        qs = qs.filter(assigned_to__isnull=True)
    elif folder == "team":
        qs = qs.filter(team__in=services.team_ids(user))
    if filters["status"] != "any":
        qs = qs.filter(status=filters["status"])
    if filters["channel"]:
        qs = (
            qs.filter(channel_account__public_id=filters["channel"])
            if _is_uuid(filters["channel"])
            else qs.none()
        )
    if filters["unread"]:
        qs = qs.filter(unread_count__gt=0)
    term = filters["q"]
    if term:
        digits = "".join(ch for ch in term if ch.isdigit()).lstrip("0")
        q = (
            Q(contact__full_name__icontains=term)
            | Q(contact__email__icontains=term)
            | Q(subject__icontains=term)
            | Q(last_message_preview__icontains=term)
        )
        if len(digits) >= 4:
            q |= Q(contact__mobile__contains=digits)
        qs = qs.filter(q)
    return qs.order_by("-last_message_at", "-id")


def _is_uuid(value: str) -> bool:
    import uuid

    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _list_context(request, filters: dict, active=None) -> dict:
    paginator = Paginator(_list_queryset(request, filters), PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))
    query = {k: v for k, v in filters.items() if v and k != "unread"}
    if filters["unread"]:
        query["unread"] = "1"
    from urllib.parse import urlencode

    return {
        "filters": filters,
        "page": page,
        "conversations": page.object_list,
        "counts": services.folder_counts(request.user, request.company),
        "active_id": str(active.public_id) if active else "",
        "query": urlencode(query),
        "list_url": reverse("app:inbox_list") + "?" + urlencode(query),
    }


def _channels(company):
    return ChannelAccount.objects.for_company(company).exclude(status=ChannelAccount.Status.DISABLED)


def _agents(company):
    return (
        services.users_with_perm(company.pk, "inbox.reply")
        .order_by("full_name")
        .only("pk", "public_id", "full_name", "email", "availability", "avatar")
    )


def _page_context(request) -> dict:
    company = request.company
    online = (
        set(get_presence().online_user_ids(scope_key(company.pk))) if request.user.is_authenticated else set()
    )
    agents = list(_agents(company))
    canned = (
        CannedResponse.objects.for_company(company)
        .filter(Q(is_shared=True) | Q(created_by=request.user))
        .filter(Q(team__isnull=True) | Q(team__in=services.team_ids(request.user)))
        .order_by("shortcut")
    )
    return {
        "channels": _channels(company),
        "agents": agents,
        "online_ids": online,
        "teams": Team.objects.for_company(company),
        "start_channels": [c for c in _channels(company) if get_adapter(c).can_start],
        "composer_data": {
            "canned": [{"shortcut": c.shortcut, "title": c.title, "body": c.body} for c in canned[:300]],
            "people": [
                {"id": str(a.public_id), "name": a.full_name}
                for a in User.objects.filter(
                    company=company, level=User.Level.COMPANY, status=User.Status.ACTIVE
                ).order_by("full_name")[:500]
            ],
            "me": {
                "id": request.user.pk,
                "name": request.user.full_name,
                "first": request.user.get_short_name(),
            },
            "maxUploadMb": settings.INBOX_MAX_UPLOAD_MB,
            "i18n": {
                "typing": _("%(name)s is typing…"),
                "noting": _("%(name)s is writing a note…"),
                "tooBig": _("%(name)s is too big (%(mb)s MB at most)."),
                "tooMany": _("10 files at most."),
                "failed": _("Not sent. Check the connection and try again."),
                "smsParts": _("%(length)s characters · %(parts)s SMS"),
                "smsUnicode": _("Bangla/emoji: 70 per SMS"),
                "smsCost": _("about ৳%(cost)s"),
                "noCanned": _("No saved reply matches. Add them in Settings → Canned replies."),
                "noPeople": _("Nobody matches."),
                "remove": _("Remove"),
                "newFrom": _("New message from %(name)s"),
            },
        },
    }


def _conversation_context(request, conversation: Conversation) -> dict:
    channel = conversation.channel_account
    adapter = get_adapter(channel)
    thread = list(
        conversation.messages.select_related("sender_user")
        .prefetch_related("attachments")
        .order_by("-id")[:80]
    )
    thread.reverse()
    events = list(
        conversation.events.select_related("user").filter(created_at__gte=thread[0].created_at)
        if thread
        else conversation.events.select_related("user")
    )
    items = sorted(
        [("m", m.created_at, m) for m in thread] + [("e", e.created_at, e) for e in events],
        key=lambda x: x[1],
    )
    can_free_text = adapter.can_send_free_text(conversation)
    templates = []
    if adapter.supports_templates:
        templates = list(
            MessageTemplate.objects.filter(
                channel_account=channel, status=MessageTemplate.Status.APPROVED
            ).order_by("name", "language")
        )
    other = (
        Conversation.objects.for_company(request.company)
        .filter(contact=conversation.contact)
        .exclude(pk=conversation.pk)
        .select_related("channel_account")
        .order_by("-last_message_at")[:6]
    )
    return {
        "conversation": conversation,
        "contact": conversation.contact,
        "channel": channel,
        "adapter": adapter,
        "items": items,
        "has_more": conversation.messages.count() > len(thread),
        "can_reply": request.user.can("inbox.reply") and channel.status != ChannelAccount.Status.DISABLED,
        "can_assign": request.user.can("inbox.assign"),
        "can_free_text": can_free_text,
        "window_ends_at": adapter.window_ends_at(conversation),
        "templates": templates,
        "other_conversations": other,
        "tags": Tag.objects.for_company(request.company),
        "conversation_tag_ids": set(conversation.tags.values_list("pk", flat=True)),
        "sms_info": sms_parts("") if channel.type == "sms" else None,
        "statuses": Conversation.Status,
        "priorities": Conversation.Priority.choices,
        **_linked_work(request, conversation),
    }


def _linked_work(request, conversation) -> dict:
    """Tickets and deals of this conversation, and whether this person may add them in one click."""
    company, user = request.company, request.user
    context = {"can_add_ticket": False, "can_add_deal": False, "linked_tickets": [], "linked_deals": []}
    if company.has_feature("helpdesk") and user.can("tickets.view_own"):
        from apps.tickets.services import visible_tickets

        context["can_add_ticket"] = True
        context["linked_tickets"] = list(
            visible_tickets(user, company).filter(conversation=conversation).order_by("-number")[:5]
        )
    if company.has_feature("sales") and user.can("deals.view_own"):
        from apps.sales.services import visible_deals

        context["can_add_deal"] = True
        context["linked_deals"] = list(
            visible_deals(user, company)
            .filter(contact=conversation.contact, status="open")
            .select_related("stage")[:5]
        )
    return context


def _get(request, conversation_id) -> Conversation:
    return services.get_visible_or_404(request.user, request.company, conversation_id)


# --- pages ----------------------------------------------------------------------------------------
@company_required
@require_perm(SEE)
@require_GET
def inbox(request, conversation_id=None):
    filters = _filters(request)
    conversation = _get(request, conversation_id) if conversation_id else None
    if (
        conversation is not None
        and request.headers.get("HX-Request")
        and request.headers.get("HX-Target") == "inbox-main"
    ):
        services.mark_read(conversation, request.user)
        context = {**_page_context(request), **_conversation_context(request, conversation)}
        return render(request, "inbox/_main.html", context)
    context = {**_page_context(request), **_list_context(request, filters, conversation)}
    if conversation is not None:
        services.mark_read(conversation, request.user)
        context.update(_conversation_context(request, conversation))
    return render(request, "inbox/inbox.html", context)


@company_required
@require_perm(SEE)
@require_GET
def conversation_list(request):
    filters = _filters(request)
    active = request.GET.get("active", "")
    context = _list_context(request, filters)
    context["active_id"] = active
    return render(request, "inbox/_list.html", context)


@company_required
@require_perm(SEE)
@require_GET
def counts(request):
    data = services.folder_counts(request.user, request.company)
    data["badge"] = data["mine_unread"] + data["unassigned"]
    return JsonResponse(data)


@company_required
@require_perm(SEE)
@require_GET
def thread_messages(request, conversation_id):
    """New messages after ?after=<message id>, or the messages ?ids=<id>,<id> drawn again."""
    conversation = _get(request, conversation_id)
    qs = conversation.messages.select_related("sender_user").prefetch_related("attachments")
    if request.GET.get("ids"):
        ids = [i for i in request.GET["ids"].split(",")[:50] if _is_uuid(i)]
        items = list(qs.filter(public_id__in=ids).order_by("id"))
        events = []
    elif request.GET.get("before"):
        before = (
            conversation.messages.filter(public_id=request.GET["before"]).first()
            if _is_uuid(request.GET["before"])
            else None
        )
        if before is None:
            raise Http404
        items = list(qs.filter(id__lt=before.id).order_by("-id")[:60])
        items.reverse()
        events = list(
            conversation.events.select_related("user")
            .filter(created_at__lt=before.created_at)
            .filter(created_at__gte=items[0].created_at if items else before.created_at)
        )
    else:
        after = None
        if _is_uuid(request.GET.get("after", "")):
            after = conversation.messages.filter(public_id=request.GET["after"]).first()
        items = list(
            qs.filter(id__gt=after.id).order_by("id")[:100] if after else qs.order_by("-id")[:30][::-1]
        )
        since = after.created_at if after else (items[0].created_at if items else timezone.now())
        events = list(conversation.events.select_related("user").filter(created_at__gt=since))
    if request.GET.get("read") == "1":
        services.mark_read(conversation, request.user)
    merged = sorted(
        [("m", m.created_at, m) for m in items] + [("e", e.created_at, e) for e in events], key=lambda x: x[1]
    )
    html = render_to_string(
        "inbox/_items.html",
        {"items": merged, "conversation": conversation, "request": request},
        request=request,
    )
    return JsonResponse(
        {
            "html": html,
            "last": str(items[-1].public_id) if items else "",
            "first": str(items[0].public_id) if items else "",
            "more": bool(request.GET.get("before")) and len(items) == 60,
        }
    )


@company_required
@require_perm(SEE)
@require_GET
def header(request, conversation_id):
    conversation = _get(request, conversation_id)
    context = {**_page_context(request), **_conversation_context(request, conversation)}
    return render(request, "inbox/_header.html", context)


@company_required
@require_perm(SEE)
@require_GET
def side_panel(request, conversation_id):
    conversation = _get(request, conversation_id)
    context = {**_page_context(request), **_conversation_context(request, conversation)}
    return render(request, "inbox/_side.html", context)


@company_required
@require_perm(SEE)
@require_GET
def composer(request, conversation_id):
    conversation = _get(request, conversation_id)
    context = {**_page_context(request), **_conversation_context(request, conversation)}
    return render(request, "inbox/_composer.html", context)


# --- writing --------------------------------------------------------------------------------------
def _json_error(text: str, status: int = 400) -> JsonResponse:
    return JsonResponse({"error": str(text)}, status=status)


def _uploads(request, channel) -> list:
    files = request.FILES.getlist("files")[:10]
    limit = min(settings.INBOX_MAX_UPLOAD_MB, get_adapter(channel).max_attachment_mb) * 1024 * 1024
    for upload in files:
        if upload.size > limit:
            raise ValidationError(
                _("%(name)s is too big (%(mb)s MB at most on this channel).")
                % {"name": upload.name, "mb": limit // (1024 * 1024)}
            )
        mime = filetypes.of_upload(upload)  # from the file's bytes, not its name or the browser
        if mime == "image/svg+xml":
            raise ValidationError(_("SVG pictures cannot be sent."))
        if filetypes.is_blocked(mime):
            raise ValidationError(_("%(name)s: this kind of file cannot be sent.") % {"name": upload.name})
    if files and not get_adapter(channel).supports_attachments:
        raise ValidationError(_("This channel cannot send files."))
    return files


def _message_html(request, message: Message) -> str:
    return render_to_string(
        "inbox/_items.html",
        {"items": [("m", message.created_at, message)], "conversation": message.conversation},
        request=request,
    )


@company_required
@require_perm(SEE, "inbox.reply")
@require_POST
def send(request, conversation_id):
    conversation = _get(request, conversation_id)
    body = request.POST.get("body", "").strip()[:10000]
    client_id = request.POST.get("client_id", "")[:64]
    template = None
    if request.POST.get("template"):
        found = MessageTemplate.objects.filter(
            channel_account=conversation.channel_account,
            public_id=request.POST["template"] if _is_uuid(request.POST["template"]) else None,
            status=MessageTemplate.Status.APPROVED,
        ).first()
        if found is None:
            return _json_error(_("Choose an approved template."))
        variables = [v.strip()[:1000] for v in request.POST.getlist("variables")][: found.variable_count]
        if len(variables) < found.variable_count or not all(variables):
            return _json_error(_("Fill in every value of the template."))
        template = {"name": found.name, "language": found.language, "variables": variables}
        body = found.render(variables)
    try:
        files = _uploads(request, conversation.channel_account)
    except ValidationError as exc:
        return _json_error(exc.messages[0])
    if not body and not files:
        return _json_error(_("Write a message first."))
    try:
        message = services.send_message(
            conversation, user=request.user, body=body, files=files, client_id=client_id, template=template
        )
    except services.SendRefused as exc:
        return _json_error(str(exc))
    return JsonResponse({"id": str(message.public_id), "html": _message_html(request, message)})


@company_required
@require_perm(SEE)
@require_POST
def note(request, conversation_id):
    conversation = _get(request, conversation_id)
    body = request.POST.get("body", "").strip()[:10000]
    if not body:
        return _json_error(_("Write a note first."))
    wanted = [i for i in request.POST.getlist("mentions") if _is_uuid(i)][:20]
    mentions = list(
        User.objects.filter(company=request.company, public_id__in=wanted, status=User.Status.ACTIVE)
    )
    mentions = [person for person in mentions if f"@{person.full_name}" in body]
    message = services.add_note(conversation, user=request.user, body=body, mentions=mentions)
    return JsonResponse({"id": str(message.public_id), "html": _message_html(request, message)})


@company_required
@require_perm(SEE, "inbox.reply")
@require_POST
def retry(request, conversation_id, message_id):
    conversation = _get(request, conversation_id)
    message = get_object_or_404(conversation.messages, public_id=message_id, status=Message.Status.FAILED)
    try:
        services.check_can_send(conversation, template=message.kind == Message.Kind.TEMPLATE)
    except services.SendRefused as exc:
        return _json_error(str(exc))
    Message.objects.filter(pk=message.pk).update(status=Message.Status.QUEUED, error="")
    message.status, message.error = Message.Status.QUEUED, ""
    services.message_status_changed(message)
    transaction.on_commit(lambda: deliver_message.delay(message.pk))
    return JsonResponse({"ok": True})


# --- actions --------------------------------------------------------------------------------------
@company_required
@require_perm(SEE)
@require_POST
def assign(request, conversation_id):
    conversation = _get(request, conversation_id)
    wanted = request.POST.get("user", "")
    if wanted == "me":
        to_user = request.user
    elif wanted:
        to_user = _agents(request.company).filter(public_id=wanted if _is_uuid(wanted) else None).first()
        if to_user is None:
            return _json_error(_("Choose someone who can answer conversations."))
    else:
        to_user = None
    taking_free_one = to_user == request.user and conversation.assigned_to_id is None
    if not request.user.can("inbox.assign") and not taking_free_one:
        raise PermissionDenied
    services.assign(conversation, to_user, by=request.user)
    return JsonResponse({"ok": True})


@company_required
@require_perm(SEE, "inbox.assign")
@require_POST
def set_team(request, conversation_id):
    conversation = _get(request, conversation_id)
    wanted = request.POST.get("team", "")
    team = None
    if wanted:
        team = (
            Team.objects.for_company(request.company)
            .filter(public_id=wanted if _is_uuid(wanted) else None)
            .first()
        )
        if team is None:
            return _json_error(_("Choose a team."))
    services.set_team(conversation, team, by=request.user)
    return JsonResponse({"ok": True})


@company_required
@require_perm(SEE)
@require_POST
def set_status(request, conversation_id):
    conversation = _get(request, conversation_id)
    status = request.POST.get("status", "")
    if status not in Conversation.Status.values:
        return _json_error(_("Unknown status."))
    until = None
    if status == Conversation.Status.SNOOZED:
        until = _snooze_until(request.POST.get("until", ""))
        if until is None or until <= timezone.now():
            return _json_error(_("Choose a time in the future."))
    try:
        services.set_status(conversation, status, by=request.user, snooze_until=until)
    except services.SendRefused as exc:
        return _json_error(str(exc))
    return JsonResponse({"ok": True})


def _snooze_until(value: str):
    now = timezone.localtime()
    presets = {
        "1h": now + dt.timedelta(hours=1),
        "3h": now + dt.timedelta(hours=3),
        "tomorrow": (now + dt.timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0),
        "week": (now + dt.timedelta(days=7 - now.weekday() if now.weekday() < 6 else 1)).replace(
            hour=9, minute=0, second=0, microsecond=0
        ),
    }
    if value in presets:
        return presets[value]
    parsed = parse_datetime(value)
    if parsed is None:
        return None
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


@company_required
@require_perm(SEE)
@require_POST
def set_priority(request, conversation_id):
    conversation = _get(request, conversation_id)
    services.set_priority(conversation, request.POST.get("priority", ""), by=request.user)
    return JsonResponse({"ok": True})


@company_required
@require_perm(SEE)
@require_POST
def set_tags(request, conversation_id):
    conversation = _get(request, conversation_id)
    ids = [int(i) for i in request.POST.getlist("tags") if str(i).isdigit()][:50]
    tags = list(Tag.objects.for_company(request.company).filter(pk__in=ids))
    services.set_tags(conversation, tags, by=request.user)
    return JsonResponse({"ok": True})


@company_required
@require_perm(SEE)
@require_POST
def mark_unread(request, conversation_id):
    conversation = _get(request, conversation_id)
    Conversation.objects.filter(pk=conversation.pk).update(unread_count=max(1, conversation.unread_count))
    services.conversation_changed(conversation, "read")
    return JsonResponse({"ok": True})


# --- starting a conversation ----------------------------------------------------------------------
@company_required
@require_perm(SEE, "inbox.reply")
@require_POST
def start(request):
    company = request.company
    channel = (
        _channels(company)
        .filter(public_id=request.POST.get("channel") if _is_uuid(request.POST.get("channel", "")) else None)
        .first()
    )
    contact = (
        Contact.objects.for_company(company)
        .filter(
            deleted_at__isnull=True,
            public_id=request.POST.get("contact") if _is_uuid(request.POST.get("contact", "")) else None,
        )
        .first()
    )
    back = request.POST.get("next") or reverse("app:inbox")
    if not back.startswith("/"):
        back = reverse("app:inbox")
    if channel is None or contact is None or not get_adapter(channel).can_start:
        flash.error(request, _("Choose a contact and a channel that can write first."))
        return redirect(back)
    body = request.POST.get("body", "").strip()[:10000]
    template = None
    if channel.type == "whatsapp":
        found = MessageTemplate.objects.filter(
            channel_account=channel,
            public_id=request.POST.get("template") if _is_uuid(request.POST.get("template", "")) else None,
            status=MessageTemplate.Status.APPROVED,
        ).first()
        if found is None:
            flash.error(request, _("WhatsApp needs an approved template to write first."))
            return redirect(back)
        variables = [v.strip() for v in request.POST.getlist("variables")][: found.variable_count]
        if len(variables) < found.variable_count or not all(variables):
            flash.error(request, _("Fill in every value of the template."))
            return redirect(back)
        template = {"name": found.name, "language": found.language, "variables": variables}
        body = found.render(variables)
    if not body:
        flash.error(request, _("Write a message first."))
        return redirect(back)
    try:
        conversation, _message = services.start_conversation(
            channel,
            contact,
            user=request.user,
            body=body,
            subject=request.POST.get("subject", "")[:255],
            template=template,
        )
    except ValueError:
        flash.error(
            request,
            _("%(name)s has no %(what)s.")
            % {
                "name": contact.full_name,
                "what": _("email address") if channel.type == "email" else _("mobile number"),
            },
        )
        return redirect(back)
    except services.SendRefused as exc:
        flash.error(request, str(exc))
        return redirect(back)
    return redirect("app:inbox_conversation", conversation.public_id)


@company_required
@require_perm(SEE)
@require_GET
def templates_for(request):
    """Approved WhatsApp templates of a channel, for the "new conversation" form."""
    channel = (
        _channels(request.company)
        .filter(public_id=request.GET.get("channel") if _is_uuid(request.GET.get("channel", "")) else None)
        .first()
    )
    if channel is None:
        return JsonResponse({"results": []})
    found = MessageTemplate.objects.filter(channel_account=channel, status=MessageTemplate.Status.APPROVED)
    return JsonResponse(
        {
            "results": [
                {
                    "id": str(t.public_id),
                    "text": f"{t.name} ({t.language})",
                    "body": t.body,
                    "variables": t.variable_count,
                }
                for t in found
            ]
        }
    )


# --- files ----------------------------------------------------------------------------------------
@company_required
@require_perm(SEE)
@require_GET
def attachment(request, attachment_id):
    found = get_object_or_404(
        Attachment.objects.select_related("message__conversation"),
        public_id=attachment_id,
        company=request.company,
    )
    if not services.can_see(request.user, found.message.conversation) or not found.file:
        raise Http404
    inline = found.mime_type.startswith(("image/", "audio/", "video/")) and found.mime_type != "image/svg+xml"
    if request.GET.get("download"):
        inline = False
    return private_file_response(
        found.file,
        as_attachment=not inline,
        filename=found.original_name,
        content_type=found.mime_type or "application/octet-stream",
    )


@company_required
@require_perm(SEE)
@require_GET
def email_html(request, message_id):
    """The full HTML of an email (already cleaned), shown in a sandboxed frame."""
    message = get_object_or_404(
        Message.objects.select_related("conversation"), public_id=message_id, company=request.company
    )
    if not services.can_see(request.user, message.conversation):
        raise Http404
    page = (
        "<!doctype html><html><head><meta charset='utf-8'><base target='_blank'>"
        "<style>body{font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif;margin:0;padding:8px;"
        "color:#1f2937;word-wrap:break-word}img{max-width:100%;height:auto}table{max-width:100%}</style>"
        f"</head><body>{message.html}</body></html>"
    )
    response = HttpResponse(page)
    response["Content-Security-Policy"] = (
        "default-src 'none'; img-src https: data: cid:; style-src 'unsafe-inline'; "
        "sandbox allow-popups allow-popups-to-escape-sandbox"
    )
    response["X-Frame-Options"] = "SAMEORIGIN"
    return response


def composer_json(context) -> str:
    return json.dumps(context["composer_data"])
