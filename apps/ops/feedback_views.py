"""“Report a problem” and My reports (company users), the fix list and the pilot page (root)."""

import datetime as dt

from django import forms
from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_POST

from apps.companies.models import Company
from apps.core import audit, ratelimit
from apps.core.access import company_required, root_required
from apps.core.realtime import push_to_root
from apps.rbac.decorators import require_perm

from . import feedback
from .models import Pilot, ProblemReport


class ReportForm(forms.Form):
    kind = forms.ChoiceField(choices=ProblemReport.Kind.choices, initial=ProblemReport.Kind.BUG)
    severity = forms.ChoiceField(
        choices=ProblemReport.Severity.choices, initial=ProblemReport.Severity.ANNOYING
    )
    text = forms.CharField(
        label=gettext_lazy("What happened?"),
        min_length=5,
        max_length=5000,
        widget=forms.Textarea(attrs={"rows": 5}),
    )
    page = forms.CharField(required=False, max_length=300)


class AnswerForm(forms.Form):
    status = forms.ChoiceField(label=gettext_lazy("Status"), choices=ProblemReport.Status.choices)
    reply = forms.CharField(
        label=gettext_lazy("Answer to the reporter"),
        required=False,
        max_length=5000,
        widget=forms.Textarea(attrs={"rows": 4}),
    )


class PilotForm(forms.Form):
    company = forms.ModelChoiceField(label=gettext_lazy("Company"), queryset=Company.objects.none())
    started_on = forms.DateField(
        label=gettext_lazy("Pilot starts"), widget=forms.DateInput(attrs={"type": "date"})
    )
    contact_person = forms.CharField(label=gettext_lazy("Contact person"), required=False, max_length=120)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["company"].queryset = Company.objects.filter(
            status__in=(Company.Status.ACTIVE, Company.Status.TRIAL), pilot__isnull=True
        ).order_by("name")
        self.fields["started_on"].initial = timezone.localdate()


# --- Company users ------------------------------------------------------------------------------
def _back(request, page: str):
    if page.startswith("/") and url_has_allowed_host_and_scheme(page, allowed_hosts={request.get_host()}):
        return redirect(page)
    return redirect("app:my_reports")


@company_required
@require_POST
def report_problem(request):
    form = ReportForm(request.POST)
    page = request.POST.get("page", "")
    if not ratelimit.take("problem-report", request.user.pk, limit=20, window=3600):
        messages.error(request, _("You sent many reports in the last hour. Please wait a little."))
        return _back(request, page)
    if not form.is_valid():
        messages.error(request, _("Please say in a few words what happened."))
        return _back(request, page)
    data = form.cleaned_data
    feedback.create_report(
        user=request.user,
        kind=data["kind"],
        severity=data["severity"],
        text=data["text"],
        page=data["page"].split("?", 1)[0],  # the path only: no search words or ids from the address
        browser=request.headers.get("User-Agent", ""),
        request=request,
    )
    messages.success(
        request, _("Thank you. The platform team sees your report now; you will be told when they answer.")
    )
    return _back(request, page)


@company_required
def my_reports(request):
    reports = feedback.visible_reports(request.user).select_related("answered_by")[:100]
    return render(
        request,
        "ops/my_reports.html",
        {"reports": reports, "all_of_company": request.user.can("settings.company")},
    )


# --- Root: fix list -----------------------------------------------------------------------------
STATUS_FILTERS = {
    "open": (ProblemReport.Status.NEW, ProblemReport.Status.PLANNED),
    "new": (ProblemReport.Status.NEW,),
    "planned": (ProblemReport.Status.PLANNED,),
    "fixed": (ProblemReport.Status.FIXED,),
    "closed": (ProblemReport.Status.CLOSED,),
}


@root_required
@require_perm("root.feedback.manage")
def feedback_list(request):
    shown = request.GET.get("status", "open")
    reports = ProblemReport.objects.select_related("company", "reported_by")
    if shown in STATUS_FILTERS:
        reports = reports.filter(status__in=STATUS_FILTERS[shown])
    counts = ProblemReport.objects.aggregate(
        open=Count("pk", filter=Q(status__in=STATUS_FILTERS["open"])),
        blocking=Count(
            "pk",
            filter=Q(status__in=STATUS_FILTERS["open"], kind="bug", severity=ProblemReport.Severity.BLOCKING),
        ),
        fixed_week=Count(
            "pk",
            filter=Q(status=ProblemReport.Status.FIXED, fixed_at__gte=timezone.now() - dt.timedelta(days=7)),
        ),
        all=Count("pk"),
    )
    return render(
        request,
        "ops/feedback_list.html",
        {
            "reports": reports[:500],
            "shown": shown,
            "counts": counts,
            "filters": list(STATUS_FILTERS) + ["all"],
        },
    )


@root_required
@require_perm("root.feedback.manage")
def feedback_detail(request, report_id):
    report = get_object_or_404(
        ProblemReport.objects.select_related("company", "reported_by", "answered_by"), public_id=report_id
    )
    form = AnswerForm(request.POST or None, initial={"status": report.status, "reply": report.reply})
    if request.method == "POST" and form.is_valid():
        changed = feedback.answer_report(
            report,
            by=request.user,
            status=form.cleaned_data["status"],
            reply=form.cleaned_data["reply"],
            request=request,
        )
        if changed:
            messages.success(request, _("Saved. The reporter is told."))
        return redirect("root:feedback_detail", report_id=report.public_id)
    others = ProblemReport.objects.filter(company=report.company).exclude(pk=report.pk)[:8]
    return render(request, "ops/feedback_detail.html", {"report": report, "form": form, "others": others})


# --- Root: pilot ----------------------------------------------------------------------------------
@root_required
@require_perm("root.feedback.manage")
def pilot(request):
    states = feedback.pilot_states()
    checklist = feedback.launch_checklist(states)
    return render(
        request,
        "ops/pilot.html",
        {
            "states": states,
            "checklist": checklist,
            "ready": all(item["ok"] for item in checklist),
            "form": PilotForm(),
            "clean_days": feedback.CLEAN_DAYS,
        },
    )


@root_required
@require_perm("root.feedback.manage")
@require_POST
def pilot_add(request):
    form = PilotForm(request.POST)
    if form.is_valid():
        company = form.cleaned_data["company"]
        Pilot.objects.create(
            company=company,
            started_on=form.cleaned_data["started_on"],
            contact_person=form.cleaned_data["contact_person"],
            added_by=request.user,
        )
        audit.log(
            "pilot.added",
            request=request,
            obj=company,
            changes={"started_on": str(form.cleaned_data["started_on"])},
        )
        push_to_root("root.feedback.changed", {"what": "pilot"})
        messages.success(request, _("%(name)s is in the pilot now.") % {"name": company.name})
    else:
        messages.error(request, " ".join(e for errors in form.errors.values() for e in errors))
    return redirect("root:pilot")


@root_required
@require_perm("root.feedback.manage")
@require_POST
def pilot_change(request, company_id, action):
    item = get_object_or_404(Pilot.objects.select_related("company"), company__public_id=company_id)
    if action == "end":
        item.ended_on = None if item.ended_on else timezone.localdate()
        item.save(update_fields=["ended_on", "updated_at"])
        audit.log("pilot.ended" if item.ended_on else "pilot.resumed", request=request, obj=item.company)
    elif action == "remove":
        audit.log("pilot.removed", request=request, obj=item.company)
        item.delete()
    else:
        return redirect("root:pilot")
    push_to_root("root.feedback.changed", {"what": "pilot"})
    return redirect("root:pilot")
