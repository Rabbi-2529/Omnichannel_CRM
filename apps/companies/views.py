"""Company panel (/app/). Phase 1: dashboard. Later phases add inbox, contacts, settings, ..."""

import json

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.core import audit, theme
from apps.core.access import company_required
from apps.core.realtime import push_to_company
from apps.rbac.decorators import require_perm

from .models import Company


@company_required
@require_perm("dashboard.view")
def dashboard(request):
    company = request.company
    team = company.users.filter(status="active").select_related("role").order_by("full_name")
    subscription = company.subscriptions.select_related("plan").first()
    my_tasks = my_overdue = None
    if request.user.can("tasks.manage"):
        from django.utils import timezone

        from apps.crm.models import Task

        open_tasks = Task.objects.for_company(company).filter(
            assigned_to=request.user, status=Task.Status.OPEN
        )
        my_tasks = list(
            open_tasks.select_related("assigned_to", "contact").order_by("due_at", "-created_at")[:6]
        )
        my_overdue = open_tasks.filter(due_at__lt=timezone.now()).count()
    inbox_stats = None
    if request.user.can("inbox.view_assigned"):
        from apps.inbox.services import inbox_stats as stats_for

        inbox_stats = stats_for(company, request.user)
    return render(
        request,
        "companies/dashboard.html",
        {
            "team": team,
            "subscription": subscription,
            "seats_used": company.users.exclude(status="inactive").count(),
            "seats_total": company.limit("max_users"),
            "my_tasks": my_tasks,
            "my_overdue": my_overdue,
            "inbox_stats": inbox_stats,
            "can_reports": request.user.can("reports.view_own"),
        },
    )


@company_required
@require_POST
def realtime_test(request):
    """Development helper: sends the user a notification so the bell, toast and sound can be checked."""
    if not settings.DEBUG:
        return redirect("app:dashboard")
    from apps.notifications.services import notify

    notify(
        request.user,
        title=_("Real-time test"),
        body=_("This notification came over the WebSocket without reloading the page."),
        link="",
        kind="info",
    )
    if request.headers.get("HX-Request"):
        return HttpResponse(status=204)
    messages.success(request, _("Test notification sent."))
    return redirect("app:dashboard")


def subscription_expired(request):
    if not request.user.is_authenticated or getattr(request, "company", None) is None:
        return redirect("home")
    if request.company.status != Company.Status.EXPIRED:
        return redirect("app:dashboard")
    return redirect("app:settings_billing")  # Phase 10: the billing page is where an expired company pays


@company_required
@require_perm("settings.company")
@require_POST
def company_appearance(request):
    """Make a look the default for everyone in the company. Users who chose their own keep it;
    everyone else's open pages change at once."""
    try:
        data = json.loads(request.body or b"{}")
        cleaned = theme.clean(data)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "invalid appearance"}, status=400)
    settings_row = request.company.settings
    before = theme.company_appearance(request.company)
    settings_row.appearance = cleaned
    settings_row.save(update_fields=["appearance", "updated_at"])
    audit.log(
        "company.appearance_changed",
        request=request,
        obj=request.company,
        changes={"from": before, "to": cleaned},
    )
    origin = str(data.get("origin") or "")[:40]
    push_to_company(request.company.pk, "ui.company_theme", {"appearance": cleaned, "origin": origin})
    return JsonResponse({"appearance": cleaned})
