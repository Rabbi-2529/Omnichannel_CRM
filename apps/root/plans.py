"""Root panel: plans (packages sold to companies)."""

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from apps.companies.models import FEATURES, Plan
from apps.core import audit
from apps.core.access import root_required
from apps.core.realtime import push_to_root
from apps.rbac.decorators import require_perm

from .forms import PlanForm


def _changed():
    push_to_root("root.plans.changed", {})


@root_required
@require_perm("root.plans.manage")
def plan_list(request):
    plans = Plan.objects.annotate(company_count=Count("companies"))
    return render(request, "root/plans/list.html", {"plans": plans, "features": FEATURES})


@root_required
@require_perm("root.plans.manage")
def plan_create(request):
    form = PlanForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        plan = form.save()
        audit.log("plan.created", request=request, obj=plan, changes={"code": plan.code})
        _changed()
        messages.success(request, _("The plan is created."))
        return redirect("root:plans")
    return render(request, "root/plans/form.html", {"form": form, "title": _("New plan")})


@root_required
@require_perm("root.plans.manage")
def plan_edit(request, code):
    plan = get_object_or_404(Plan, code=code)
    form = PlanForm(request.POST or None, instance=plan)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log("plan.updated", request=request, obj=plan, changes={"fields": form.changed_data})
        _changed()
        messages.success(request, _("The plan is saved. Companies on it use the new limits at once."))
        return redirect("root:plans")
    in_use = plan.companies.count()
    return render(
        request, "root/plans/form.html", {"form": form, "title": plan.name, "plan": plan, "in_use": in_use}
    )


@root_required
@require_perm("root.plans.manage")
@require_POST
def plan_toggle(request, code):
    plan = get_object_or_404(Plan, code=code)
    plan.is_active = not plan.is_active
    plan.save(update_fields=["is_active", "updated_at"])
    audit.log("plan.enabled" if plan.is_active else "plan.disabled", request=request, obj=plan)
    _changed()
    if plan.is_active:
        messages.success(request, _("%(plan)s can be chosen for companies again.") % {"plan": plan.name})
    else:
        messages.success(
            request,
            _("%(plan)s is disabled. Companies already on it keep it; new companies cannot choose it.")
            % {"plan": plan.name},
        )
    return redirect("root:plans")
