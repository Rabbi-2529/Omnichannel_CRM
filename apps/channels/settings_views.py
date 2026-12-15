"""Settings -> Channels: connect, check, edit, turn off and remove channels."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from apps.accounts.impersonation import impersonator_id, is_impersonating, valid_impersonator
from apps.company_admin.views import render_settings
from apps.core import audit
from apps.core.access import company_required
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm

from . import meta_app, meta_login, services
from .adapters import ADAPTERS, get_adapter
from .adapters.base import ConnectError, SendError
from .forms import ChannelForm, WidgetForm
from .models import CHANNEL_COLORS, CHANNEL_ICONS, ChannelAccount

PERM = "settings.channels"

TYPE_HINTS = {
    "webchat": gettext_lazy("A chat bubble on your website. Copy one line of code into the site."),
    "sms": gettext_lazy("Send SMS from the inbox with your SMS account (sms_server API key)."),
    "email": gettext_lazy("Your support mailbox: emails become conversations, replies go out from it."),
    "whatsapp": gettext_lazy("WhatsApp Business Cloud API number. Templates outside the 24-hour window."),
    "messenger": gettext_lazy("Messages to your Facebook page."),
    "instagram": gettext_lazy("Direct messages to your Instagram professional account."),
    "telegram": gettext_lazy("A Telegram bot made with @BotFather."),
}


def _channel(request, channel_id) -> ChannelAccount:
    return get_for_company_or_404(
        ChannelAccount.objects.select_related("default_team"), request.company, public_id=channel_id
    )


def _meta_setup(request, channel_type: str):
    """What to copy into the Meta app, for a root user who is logged in as this company."""
    if channel_type not in ("whatsapp", "messenger", "instagram") or not is_impersonating(request):
        return None
    root = valid_impersonator(impersonator_id(request))
    return meta_app.setup() if root and root.can("root.settings.manage") else None


@company_required
@require_perm(PERM)
def channel_list(request):
    company = request.company
    channels = (
        ChannelAccount.objects.for_company(company)
        .annotate(open_count=Count("conversations", filter=~Q(conversations__status="resolved")))
        .select_related("default_team")
        .order_by("type", "name")
    )
    return render_settings(
        request,
        "channels/settings/list.html",
        {
            "channels": channels,
            "used": services.live_channels(company).count(),
            "limit": company.limit("max_channels"),
        },
    )


@company_required
@require_perm(PERM)
def channel_add(request):
    company = request.company
    types = []
    for value, label in ChannelAccount.Type.choices:
        types.append(
            {
                "value": value,
                "label": label,
                "icon": CHANNEL_ICONS[value],
                "color": CHANNEL_COLORS[value],
                "hint": TYPE_HINTS[value],
                "allowed": company.has_feature(services.FEATURE_FOR_TYPE[value]),
            }
        )
    return render_settings(
        request,
        "channels/settings/add.html",
        {
            "types": types,
            "used": services.live_channels(company).count(),
            "limit": company.limit("max_channels"),
        },
    )


@company_required
@require_perm(PERM)
def channel_create(request, channel_type):
    if channel_type not in ADAPTERS:
        raise Http404
    company = request.company
    label = dict(ChannelAccount.Type.choices)[channel_type]
    # Pages from "Continue with Facebook"; ?by_hand=1 shows the boxes for the page ID and token instead.
    pages = []
    if channel_type == "messenger" and not request.GET.get("by_hand"):
        pages = meta_login.saved_pages(request)
    form = ChannelForm(request.POST or None, company=company, channel_type=channel_type, pages=pages)
    if not request.POST:
        form.initial.setdefault("name", label)
    if request.method == "POST" and form.is_valid():
        values = form.values()
        if pages:
            connected = (
                services.live_channels(company)
                .filter(type=channel_type, external_id=values["external_id"])
                .first()
            )
            if connected:  # the same page again: the person wants a working token
                token = values["credentials"]["access_token"]
                ok, text = services.renew_token(connected, token, by=request.user, request=request)
                meta_login.forget(request)
                if ok:
                    text = _("This page was connected already. It has a new token now. %(result)s") % {
                        "result": text
                    }
                (messages.success if ok else messages.warning)(request, text)
                return redirect("app:settings_channel", connected.public_id)
        try:
            channel = services.create_channel(
                company,
                channel_type=channel_type,
                name=form.cleaned_data["name"],
                credentials=values["credentials"],
                settings=values["settings"],
                external_id=values["external_id"],
                by=request.user,
                request=request,
            )
        except ValidationError as exc:
            form.add_error(None, exc.messages[0])
        else:
            meta_login.forget(request)
            if form.cleaned_data.get("default_team"):
                ChannelAccount.objects.filter(pk=channel.pk).update(
                    default_team=form.cleaned_data["default_team"]
                )
            if channel_type == "webchat":
                messages.success(
                    request, _("The website chat is ready. Copy the code below into your website.")
                )
            else:
                ok, text = services.connect_and_test(channel)
                (messages.success if ok else messages.warning)(request, text)
            return redirect("app:settings_channel", channel.public_id)
    return render_settings(
        request,
        "channels/settings/form.html",
        {
            "form": form,
            "channel_type": channel_type,
            "type_label": label,
            "icon": CHANNEL_ICONS[channel_type],
            "color": CHANNEL_COLORS[channel_type],
            "hint": TYPE_HINTS[channel_type],
            "title": _("Connect %(type)s") % {"type": label},
            "facebook_pages": pages,
            "facebook_ready": meta_app.linked(),
            "meta_setup": _meta_setup(request, channel_type),
        },
    )


@company_required
@require_perm(PERM)
def facebook_start(request):
    """The "Continue with Facebook" button."""
    if not meta_app.linked():
        raise Http404
    return redirect(meta_login.start(request))


@company_required
@require_perm(PERM)
def facebook_return(request):
    """Facebook sends the person back here. The next page has a clean address, without the code."""
    if not meta_app.linked():
        raise Http404
    try:
        meta_login.finish(request)
    except meta_login.LoginError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, _("Facebook gave the token. Choose your page, then click “Connect and check”.")
        )
    return redirect("app:settings_channel_create", "messenger")


@company_required
@require_perm(PERM)
def channel_detail(request, channel_id):
    channel = _channel(request, channel_id)
    form = ChannelForm(
        request.POST if request.POST.get("part") == "channel" else None,
        company=request.company,
        channel_type=channel.type,
        instance=channel,
    )
    widget_form = None
    if channel.type == "webchat":
        widget_form = WidgetForm(
            request.POST if request.POST.get("part") == "widget" else None, instance=channel.widget
        )
    if request.method == "POST" and request.POST.get("part") == "channel" and form.is_valid():
        values = form.values()
        changed_secret = any(form.cleaned_data.get(name) for name in form.secret_fields())
        channel.name = form.cleaned_data["name"]
        channel.default_team = form.cleaned_data.get("default_team")
        channel.credentials = values["credentials"]
        channel.settings = values["settings"]
        channel.external_id = values["external_id"]
        try:
            channel.save()
        except Exception:  # noqa: BLE001 - unique external id
            form.add_error(None, _("This account is already connected (here or in another company)."))
        else:
            audit.log(
                "channel.updated",
                request=request,
                obj=channel,
                changes={"name": channel.name, "secret_changed": changed_secret},
            )
            if channel.type == "webchat":
                services.channels_changed(channel.company_id, channel)
                messages.success(request, _("Saved."))
            else:
                ok, text = services.connect_and_test(channel)
                (messages.success if ok else messages.warning)(request, text)
            return redirect("app:settings_channel", channel.public_id)
    if (
        widget_form is not None
        and request.method == "POST"
        and request.POST.get("part") == "widget"
        and widget_form.is_valid()
    ):
        widget_form.save()
        audit.log("widget.updated", request=request, obj=channel)
        services.channels_changed(channel.company_id, channel)
        messages.success(
            request, _("The chat widget is saved. Websites show the change on their next page load.")
        )
        return redirect("app:settings_channel", channel.public_id)
    balance = None
    adapter = get_adapter(channel)
    context = {
        "channel": channel,
        "form": form,
        "widget_form": widget_form,
        "adapter": adapter,
        "hint": TYPE_HINTS[channel.type],
        "title": channel.name,
        "balance": balance,
        "templates": channel.templates.order_by("name", "language") if channel.type == "whatsapp" else [],
        "open_count": channel.conversations.exclude(status="resolved").count(),
        "total_count": channel.conversations.count(),
    }
    if channel.type == "webchat":
        context["embed_url"] = request.build_absolute_uri(f"/widget/{channel.widget.key}.js")
    if channel.type == "telegram":
        context["webhook_url"] = adapter.webhook_url()
    if channel.type in ("whatsapp", "messenger", "instagram"):
        context["meta_webhook_url"] = meta_app.callback_url()
        context["meta_setup"] = _meta_setup(request, channel.type)
    return render_settings(request, "channels/settings/detail.html", context)


@company_required
@require_perm(PERM)
@require_POST
def channel_test(request, channel_id):
    channel = _channel(request, channel_id)
    ok, text = services.connect_and_test(channel)
    (messages.success if ok else messages.warning)(request, text)
    return redirect("app:settings_channel", channel.public_id)


@company_required
@require_perm(PERM)
@require_POST
def channel_toggle(request, channel_id):
    channel = _channel(request, channel_id)
    enable = request.POST.get("enable") == "1"
    try:
        services.set_enabled(channel, enable, by=request.user, request=request)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
    else:
        messages.success(
            request,
            _("The channel is on again.") if enable else _("The channel is off. Its conversations are kept."),
        )
    return redirect("app:settings_channel", channel.public_id)


@company_required
@require_perm(PERM)
@require_POST
def channel_delete(request, channel_id):
    channel = _channel(request, channel_id)
    try:
        services.delete_channel(channel, by=request.user, request=request)
    except ValidationError as exc:
        messages.error(request, exc.messages[0])
        return redirect("app:settings_channel", channel.public_id)
    messages.success(request, _("The channel is removed."))
    return redirect("app:settings_channels")


@company_required
@require_perm(PERM)
@require_POST
def sync_templates(request, channel_id):
    channel = _channel(request, channel_id)
    if channel.type != "whatsapp":
        raise Http404
    try:
        count = get_adapter(channel).sync_templates()
    except (ConnectError, SendError) as exc:
        messages.error(request, str(getattr(exc, "reason", exc)))
    else:
        messages.success(request, _("%(count)s templates copied from WhatsApp.") % {"count": count})
    return redirect("app:settings_channel", channel.public_id)


@company_required
@require_perm(PERM)
@require_POST
def sms_balance(request, channel_id):
    channel = _channel(request, channel_id)
    if channel.type != "sms":
        raise Http404
    try:
        balance = get_adapter(channel).balance()
    except ConnectError as exc:
        messages.error(request, str(exc))
    except Exception:  # noqa: BLE001
        messages.error(request, _("The SMS server could not be reached."))
    else:
        messages.success(request, _("SMS balance: %(balance)s") % {"balance": balance})
    return redirect("app:settings_channel", channel.public_id)
