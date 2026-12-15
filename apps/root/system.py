"""Root panel: platform settings and the audit log."""

import datetime as dt

from django.contrib import messages
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.channels import meta_app
from apps.companies.models import Company
from apps.core import audit, platform
from apps.core.access import root_required
from apps.core.datatables import datatable_response, is_datatable_request
from apps.core.emails import send_templated_email
from apps.core.models import AuditLog
from apps.core.templatetags.ui import pretty_json
from apps.rbac.decorators import require_perm

from .forms import AuditFilterForm, PlatformSettingsForm


@root_required
@require_perm("root.settings.manage")
def settings_view(request):
    form = PlatformSettingsForm(request.POST or None, request.FILES or None, instance=platform.load())
    if request.method == "POST" and form.is_valid():
        row = form.save(commit=False)
        row.updated_by = request.user
        row.save()
        form.delete_old_files()
        # Only the names of changed fields go to the audit log, never their values.
        audit.log("settings.updated", request=request, changes={"fields": form.changed_fields()})
        messages.success(request, _("The settings are saved."))
        return redirect("root:settings")
    return render(
        request,
        "root/settings.html",
        {
            "form": form,
            "row": form.instance,
            "meta_setup": meta_app.setup(),
            "meta_linked": meta_app.linked(),
        },
    )


@root_required
@require_perm("root.settings.manage")
@require_POST
def settings_test_email(request):
    """Send a test email to me now (not through the queue), so a wrong SMTP setting shows at once."""
    try:
        send_templated_email(
            request.user.email,
            "test",
            {"full_name": request.user.full_name},
            language=request.user.language or None,
        )
    except Exception as error:  # noqa: BLE001 - any SMTP or network error is shown to root
        messages.error(request, _("The email could not be sent: %(error)s") % {"error": error})
    else:
        audit.log("settings.test_email_sent", request=request, changes={"to": request.user.email})
        messages.success(request, _("A test email was sent to %(email)s.") % {"email": request.user.email})
    return redirect("root:settings")


def _search_audit(queryset, term):
    return queryset.filter(
        Q(action__icontains=term)
        | Q(object_repr__icontains=term)
        | Q(actor__email__icontains=term)
        | Q(actor__full_name__icontains=term)
        | Q(company__name__icontains=term)
        | Q(ip_address__startswith=term)
    )


def _filter_audit(queryset, params):
    form = AuditFilterForm(params)
    if not form.is_valid():
        return queryset
    data = form.cleaned_data
    if data.get("group"):
        queryset = queryset.filter(action__startswith=data["group"])
    if data.get("company"):
        queryset = queryset.filter(company__public_id=data["company"])
    zone = timezone.get_current_timezone()
    if data.get("date_from"):
        queryset = queryset.filter(created_at__gte=dt.datetime.combine(data["date_from"], dt.time.min, zone))
    if data.get("date_to"):
        queryset = queryset.filter(created_at__lte=dt.datetime.combine(data["date_to"], dt.time.max, zone))
    return queryset


def _audit_details(entry) -> dict:
    if not entry.changes:
        return {}
    html = format_html('<pre class="m-0 small audit-changes">{}</pre>', pretty_json(entry.changes))
    return {"data-details": html}


AUDIT_COLUMNS = ["created_at", "action", "actor__full_name", "company__name", "ip_address", None]


@root_required
@require_perm("root.audit.view")
def audit_log(request):
    if is_datatable_request(request):
        return datatable_response(
            request,
            AuditLog.objects.select_related("actor", "impersonator", "company"),
            columns=AUDIT_COLUMNS,
            search=_search_audit,
            filters=_filter_audit,
            row_template="root/_audit_row.html",
            row_attrs=_audit_details,
            default_order=["-created_at"],
        )
    form = AuditFilterForm(request.GET or None)
    company = None
    if form.is_valid() and form.cleaned_data.get("company"):
        company = Company.objects.filter(public_id=form.cleaned_data["company"]).first()
    return render(request, "root/audit_log.html", {"form": form, "filter_company": company})
