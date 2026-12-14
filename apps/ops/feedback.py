"""The pilot: problem reports from company users (the fix list) and each pilot company's
“2 weeks of real work with no blocking bug”, plus the launch checklist built on both."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import override

from apps.core import audit
from apps.core.realtime import push_to_company, push_to_root

from .models import Alert, Backup, Pilot, ProblemReport, RestoreDrill

CLEAN_DAYS = 14
LAUNCH_MIN_PILOTS = 2


# --- Reports --------------------------------------------------------------------------------------
def root_handlers():
    from apps.accounts.models import User

    return (
        User.objects.filter(level=User.Level.ROOT, status=User.Status.ACTIVE)
        .filter(role__company__isnull=True, role__permissions__code="root.feedback.manage")
        .distinct()
    )


def _push(report: ProblemReport) -> None:
    push_to_root("root.feedback.changed", {"id": str(report.public_id)})
    push_to_company(report.company_id, "ops.report", {"id": str(report.public_id)})


def create_report(*, user, kind: str, severity: str, text: str, page: str, browser: str, request=None):
    from apps.core.emails import queue_email
    from apps.notifications.services import notify

    if kind != ProblemReport.Kind.BUG:
        severity = ProblemReport.Severity.MINOR  # only bugs can block work
    with transaction.atomic():
        report = ProblemReport.objects.create(
            company=user.company,
            reported_by=user,
            kind=kind,
            severity=severity,
            text=text.strip()[:5000],
            page=page[:300],
            browser=browser[:300],
        )
        audit.log("feedback.created", request=request, obj=report, company=user.company_id)
        link = reverse("root:feedback_detail", args=[report.public_id])
        for person in root_handlers():
            with override(person.language or None):
                title = (
                    _("Blocking problem at %(company)s")
                    if report.is_blocking
                    else _("New report from %(company)s")
                ) % {"company": user.company.name}
                notify(person, title=title, body=report.text[:200], link=link, kind="feedback")
                if report.is_blocking:
                    queue_email(
                        person.email,
                        "ops_report",
                        {
                            "title": title,
                            "body": report.text[:2000],
                            "who": f"{user.full_name} <{user.email}>",
                            "page": report.page,
                            "link": settings.SITE_URL.rstrip("/") + link,
                            "full_name": person.full_name,
                        },
                        language=person.language or None,
                    )
        transaction.on_commit(lambda: _push(report))
    return report


def answer_report(report: ProblemReport, *, by, status: str, reply: str, request=None) -> list[str]:
    from apps.notifications.services import notify

    changed = []
    now = timezone.now()
    if status != report.status:
        changed.append("status")
        report.status = status
        report.fixed_at = now if status == ProblemReport.Status.FIXED else None
    reply = reply.strip()[:5000]
    if reply != report.reply:
        changed.append("reply")
        report.reply = reply
    if not changed:
        return changed
    report.answered_by, report.answered_at = by, now
    with transaction.atomic():
        report.save()
        audit.log(
            "feedback.updated",
            request=request,
            obj=report,
            company=report.company_id,
            changes={"status": report.status, "reply": bool(report.reply)},
        )
        person = report.reported_by
        if person is not None and person.is_active:
            with override(person.language or None):
                notify(
                    person,
                    title=_("Your report: %(status)s") % {"status": report.get_status_display()},
                    body=report.reply[:200] or report.text[:200],
                    link=reverse("app:my_reports"),
                    kind="feedback",
                )
        transaction.on_commit(lambda: _push(report))
    return changed


def visible_reports(user):
    reports = ProblemReport.objects.for_company(user.company).select_related("reported_by")
    if not user.can("settings.company"):
        reports = reports.filter(reported_by=user)
    return reports


# --- Pilots ---------------------------------------------------------------------------------------
@dataclass
class PilotState:
    pilot: Pilot
    day: int
    clean_since: datetime | None
    clean_days: int
    open_blocking: int
    open_reports: int
    reports: int
    messages: int
    active_users: int
    users: int

    @property
    def passed(self) -> bool:
        return self.clean_since is not None and self.clean_days >= CLEAN_DAYS and self.messages > 0

    @property
    def percent(self) -> int:
        return min(100, int(self.clean_days * 100 / CLEAN_DAYS))

    @property
    def days_left(self) -> int:
        return max(0, CLEAN_DAYS - self.clean_days)


def pilot_state(pilot: Pilot, now=None) -> PilotState:
    from apps.inbox.models import Message

    now = now or timezone.now()
    if pilot.ended_on:
        now = min(now, timezone.make_aware(datetime.combine(pilot.ended_on, time.max)))
    start = timezone.make_aware(datetime.combine(pilot.started_on, time.min))
    company = pilot.company
    reports = ProblemReport.objects.filter(company=company, created_at__gte=start)
    blocking = reports.filter(kind=ProblemReport.Kind.BUG, severity=ProblemReport.Severity.BLOCKING)
    open_blocking = blocking.filter(
        status__in=(ProblemReport.Status.NEW, ProblemReport.Status.PLANNED)
    ).count()
    clean_since = None
    if open_blocking == 0:
        fixed = blocking.filter(status=ProblemReport.Status.FIXED).order_by("-fixed_at").first()
        clean_since = max(start, fixed.fixed_at) if fixed and fixed.fixed_at else start
        clean_since = min(clean_since, now)
    users = company.users.filter(status="active")
    return PilotState(
        pilot=pilot,
        day=max(0, (now - start).days) + 1 if now >= start else 0,
        clean_since=clean_since,
        clean_days=(now - clean_since).days if clean_since else 0,
        open_blocking=open_blocking,
        open_reports=reports.filter(
            status__in=(ProblemReport.Status.NEW, ProblemReport.Status.PLANNED)
        ).count(),
        reports=reports.count(),
        messages=Message.objects.filter(company=company, created_at__gte=start, created_at__lte=now).count(),
        active_users=users.filter(last_seen_at__gte=now - timedelta(days=7)).count(),
        users=users.count(),
    )


def pilot_states() -> list[PilotState]:
    return [pilot_state(p) for p in Pilot.objects.select_related("company")]


def launch_checklist(states: list[PilotState]) -> list[dict]:
    """What “ready to launch” means (docs/PROJECT_PLAN.md, Phase 12 “Done when”)."""
    passed = [s for s in states if s.passed]
    drill = RestoreDrill.objects.filter(status=RestoreDrill.Status.PASSED).first()
    drill_fresh = drill is not None and drill.created_at >= timezone.now() - timedelta(
        days=settings.ALERT_DRILL_DAYS
    )
    last_backup = Backup.objects.filter(status=Backup.Status.OK).first()
    critical = Alert.objects.filter(resolved_at__isnull=True, level=Alert.Level.CRITICAL).count()
    open_blocking = ProblemReport.objects.filter(
        kind=ProblemReport.Kind.BUG,
        severity=ProblemReport.Severity.BLOCKING,
        status__in=(ProblemReport.Status.NEW, ProblemReport.Status.PLANNED),
    ).count()
    return [
        {
            "ok": len(passed) >= LAUNCH_MIN_PILOTS,
            "label": _("At least %(n)s pilot companies worked %(days)s days with no blocking bug")
            % {"n": LAUNCH_MIN_PILOTS, "days": CLEAN_DAYS},
            "value": _("%(passed)s of %(total)s passed") % {"passed": len(passed), "total": len(states)},
        },
        {
            "ok": open_blocking == 0,
            "label": _("No blocking problem is open (any company)"),
            "value": str(open_blocking),
        },
        {
            "ok": drill_fresh,
            "label": _("A restore drill passed in the last %(days)s days")
            % {"days": settings.ALERT_DRILL_DAYS},
            "value": timezone.localtime(drill.created_at).strftime("%d %b %Y") if drill else _("never"),
        },
        {
            "ok": last_backup is not None and last_backup.uploaded,
            "label": _("The last backup was copied off this server"),
            "value": timezone.localtime(last_backup.created_at).strftime("%d %b %Y %H:%M")
            if last_backup
            else _("never"),
        },
        {
            "ok": critical == 0,
            "label": _("No critical alert is open"),
            "value": str(critical),
        },
    ]
