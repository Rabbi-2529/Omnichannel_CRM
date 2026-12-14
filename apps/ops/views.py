"""Settings → Your data (a company's full export), root's export of a company, and the root
System page (health, alerts, backups, restore drills, blocked-content reports)."""

from django.conf import settings
from django.contrib import messages
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.companies.models import Company
from apps.company_admin.views import render_settings
from apps.core import audit, csp
from apps.core.access import company_required, root_required
from apps.core.files import private_file_response
from apps.rbac.decorators import require_perm

from . import exports, monitor
from .models import Alert, Backup, DataExport, RestoreDrill


def _download(request, export: DataExport):
    if not export.is_ready:
        raise Http404
    DataExport.objects.filter(pk=export.pk).update(downloads=F("downloads") + 1)
    audit.log(
        "company.export_downloaded",
        request=request,
        obj=export.company,
        company=export.company_id,
        changes={"export": str(export.public_id)},
    )
    return private_file_response(
        export.file,
        filename=export.filename(),
        content_type="application/zip",
        cache_control="private, no-store",
    )


# --- Settings → Your data -------------------------------------------------------------------------
@company_required
@require_perm("company.export_data")
def company_data(request):
    company = request.company
    if request.method == "POST":
        try:
            exports.request_export(company, by=request.user, include_files=request.POST.get("files") == "1")
        except exports.ExportBusy:
            messages.warning(
                request, _("An export is already being made. You will be told when it is ready.")
            )
        else:
            messages.success(request, _("The export is being made. You will be told when it is ready."))
        return redirect("app:settings_data")
    rows = DataExport.objects.for_company(company).select_related("requested_by")[:10]
    return render_settings(
        request,
        "ops/company_data.html",
        {"exports": rows, "busy": any(e.is_busy for e in rows), "keep_days": exports.KEEP_DAYS},
    )


@company_required
@require_perm("company.export_data")
def company_data_download(request, export_id):
    export = get_object_or_404(DataExport.objects.for_company(request.company), public_id=export_id)
    return _download(request, export)


# --- Root: a company's export ----------------------------------------------------------------------
@root_required
@require_perm("root.companies.close")
@require_POST
def root_company_export(request, company_id):
    company = get_object_or_404(Company, public_id=company_id)
    try:
        exports.request_export(
            company, by=request.user, by_root=True, include_files=request.POST.get("files") == "1"
        )
    except exports.ExportBusy:
        messages.warning(request, _("An export of this company is already being made."))
    else:
        messages.success(request, _("The export is being made. You will be told when it is ready."))
    return redirect("root:company_detail", company_id=company.public_id)


@root_required
@require_perm("root.companies.close")
def root_company_export_download(request, company_id, export_id):
    export = get_object_or_404(
        DataExport.objects.select_related("company"), public_id=export_id, company__public_id=company_id
    )
    return _download(request, export)


# --- Root: System ---------------------------------------------------------------------------------
@root_required
@require_perm("root.system.view")
def system(request):
    checks = monitor.run_checks()
    context = {
        "checks": checks,
        "failing": sum(1 for c in checks if not c.ok and not c.skipped),
        "last_watch": monitor.last_check_at(),
        "open_alerts": Alert.objects.filter(resolved_at__isnull=True),
        "closed_alerts": Alert.objects.filter(resolved_at__isnull=False)[:10],
        "backups": Backup.objects.select_related("started_by")[:15],
        "drills": RestoreDrill.objects.select_related("backup", "started_by")[:8],
        "backup_on": settings.BACKUP_ENABLED,
        "backup_key": bool(settings.BACKUP_ENCRYPTION_KEY),
        "backup_busy": Backup.objects.filter(status=Backup.Status.RUNNING).exists()
        or RestoreDrill.objects.filter(status=RestoreDrill.Status.RUNNING).exists(),
        "keep_days": settings.BACKUP_KEEP_DAYS,
        "offsite": bool(settings.BACKUP_UPLOAD_COMMAND),
        "csp_reports": csp.recent()[:15],
        "csp_report_only": settings.CSP_REPORT_ONLY,
    }
    return render(request, "ops/system.html", context)


@root_required
@require_perm("root.system.manage")
@require_POST
def system_run(request, what):
    from . import tasks

    if what not in ("backup", "drill"):
        raise Http404
    if not settings.BACKUP_ENCRYPTION_KEY:
        messages.error(request, _("Set BACKUP_ENCRYPTION_KEY first: backups are never stored unencrypted."))
        return redirect("root:system")
    busy = (
        Backup.objects.filter(status=Backup.Status.RUNNING).exists()
        or RestoreDrill.objects.filter(status=RestoreDrill.Status.RUNNING).exists()
    )
    if busy:
        messages.warning(request, _("A backup or restore drill is already running."))
        return redirect("root:system")
    if what == "backup":
        tasks.run_backup.delay("root", request.user.pk)
        audit.log("system.backup_started", request=request)
        messages.success(request, _("The backup has started. This page shows it when it is done."))
    else:
        if not Backup.objects.filter(status=Backup.Status.OK).exists():
            messages.error(request, _("There is no backup to restore yet."))
            return redirect("root:system")
        tasks.run_drill.delay("root", request.user.pk)
        audit.log("system.drill_started", request=request)
        messages.success(request, _("The restore drill has started. This page shows it when it is done."))
    return redirect("root:system")
