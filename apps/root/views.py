"""Root panel (/root/) dashboard. Companies, plans, staff, settings and the audit log have their own
modules (companies.py, plans.py, staff.py, system.py)."""

from datetime import timedelta

from django.db.models import Count
from django.shortcuts import render
from django.utils import timezone

from apps.accounts.models import User
from apps.companies.models import Company, Subscription
from apps.core.access import root_required
from apps.rbac.decorators import require_perm


@root_required
@require_perm("root.dashboard")
def dashboard(request):
    by_status = dict(Company.objects.values_list("status").annotate(n=Count("id")))
    now = timezone.now()
    soon = now + timedelta(days=7)
    ending = (
        Subscription.objects.filter(
            ends_at__isnull=False,
            ends_at__lte=soon,
            ends_at__gte=now,
            company__status__in=Company.LOGIN_STATUSES,
        )
        .select_related("company", "plan")
        .order_by("ends_at")
    )
    return render(
        request,
        "root/dashboard.html",
        {
            "companies_total": sum(by_status.values()),
            "expired_count": by_status.get(Company.Status.EXPIRED, 0),
            "closed_count": by_status.get(Company.Status.CLOSED, 0),
            "by_status": [(label, by_status.get(value, 0), value) for value, label in Company.Status.choices],
            "company_users": User.objects.filter(level=User.Level.COMPANY).exclude(status="inactive").count(),
            "trials_ending": ending.filter(status=Subscription.Status.TRIAL)[:8],
            "expiring": ending.exclude(status=Subscription.Status.TRIAL)[:8],
            "root_team": User.objects.filter(level=User.Level.ROOT, status="active").select_related("role"),
            "recent_companies": Company.objects.select_related("plan").order_by("-created_at")[:6],
        },
    )
