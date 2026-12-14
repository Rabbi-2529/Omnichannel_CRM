"""Settings -> Inbox (assignment rules, away message) and Settings -> Canned replies."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.company_admin.views import render_settings
from apps.core import audit
from apps.core.access import company_required
from apps.core.realtime import push_to_company
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.decorators import require_perm

from .forms import CannedResponseForm, InboxSettingsForm
from .models import CannedResponse


@company_required
@require_perm("settings.company")
def inbox_settings(request):
    company_settings = request.company.settings
    form = InboxSettingsForm(request.POST or None, instance=company_settings)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log("company.inbox_settings", request=request, obj=request.company, changes=form.cleaned_data)
        push_to_company(request.company.pk, "company.changed", {"what": "inbox"})
        messages.success(request, _("Inbox settings are saved."))
        return redirect("app:settings_inbox")
    return render_settings(request, "inbox/settings/inbox.html", {"form": form})


def _canned_for(request):
    user = request.user
    qs = CannedResponse.objects.for_company(request.company).select_related("team", "created_by")
    return qs.filter(Q(is_shared=True) | Q(created_by=user))


def _may_change(request, canned) -> bool:
    return canned.created_by_id == request.user.pk or request.user.can("settings.canned")


@company_required
@require_perm("inbox.view_assigned")
def canned_list(request):
    return render_settings(
        request,
        "inbox/settings/canned.html",
        {
            "replies": _canned_for(request).order_by("shortcut"),
            "can_manage": request.user.can("settings.canned"),
        },
    )


@company_required
@require_perm("inbox.view_assigned")
def canned_create(request):
    return _canned_form(request, None)


@company_required
@require_perm("inbox.view_assigned")
def canned_edit(request, canned_id):
    canned = get_for_company_or_404(_canned_for(request), request.company, public_id=canned_id)
    if not _may_change(request, canned):
        raise PermissionDenied
    return _canned_form(request, canned)


def _canned_form(request, canned):
    form = CannedResponseForm(
        request.POST or None, company=request.company, instance=canned, user=request.user
    )
    if not request.user.can("settings.canned"):
        form.fields["is_shared"].disabled = True  # only managers share replies with everyone
        form.fields["is_shared"].initial = False
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        audit.log(
            "canned.updated" if canned else "canned.created",
            request=request,
            obj=saved,
            changes={"shortcut": saved.shortcut},
        )
        push_to_company(request.company.pk, "inbox.canned", {})
        messages.success(request, _("The reply is saved."))
        return redirect("app:settings_canned")
    return render_settings(
        request,
        "inbox/settings/canned_form.html",
        {"form": form, "canned": canned, "title": f"/{canned.shortcut}" if canned else _("New canned reply")},
    )


@company_required
@require_perm("inbox.view_assigned")
@require_POST
def canned_delete(request, canned_id):
    canned = get_for_company_or_404(_canned_for(request), request.company, public_id=canned_id)
    if not _may_change(request, canned):
        raise PermissionDenied
    audit.log("canned.deleted", request=request, obj=canned, changes={"shortcut": canned.shortcut})
    canned.delete()
    push_to_company(request.company.pk, "inbox.canned", {})
    messages.success(request, _("The reply is deleted."))
    return redirect("app:settings_canned")
