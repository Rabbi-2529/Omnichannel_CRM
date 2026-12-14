"""Phase 12 pilot tools: “Report a problem”, the root fix list, the pilot clock, the launch
checklist, and the in-app help guides."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.companies.models import Company
from apps.notifications.models import Notification
from apps.ops import feedback
from apps.ops.models import Backup, Pilot, ProblemReport, RestoreDrill
from apps.rbac.services import get_or_create_root_roles

from .conftest import logged_in

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("no_root_2fa")]


def _report(client, **data):
    payload = {
        "kind": "bug",
        "severity": "annoying",
        "text": "The send button does nothing",
        "page": "/app/inbox/",
    }
    payload.update(data)
    return client.post(reverse("app:report_problem"), payload)


def _support():
    return User.objects.create_root_user(
        "support@platform.test", "Support", password="x", role=get_or_create_root_roles()["support"]
    )


# --- Reporting ------------------------------------------------------------------------------------
def test_agent_reports_a_blocking_bug_and_root_is_told(
    agent, root_user, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        response = _report(logged_in(agent), severity="blocking", page="/app/contacts/?q=karim&page=2")
    assert response.status_code == 302 and response["Location"] == "/app/contacts/?q=karim&page=2"
    report = ProblemReport.objects.get()
    assert report.company == agent.company and report.reported_by == agent
    assert report.page == "/app/contacts/"  # the path only, no search words
    assert report.is_blocking and report.status == ProblemReport.Status.NEW
    note = Notification.objects.get(user=root_user, kind="feedback")
    assert "Blocking" in note.title and note.link == reverse("root:feedback_detail", args=[report.public_id])
    assert len(mailoutbox) == 1 and "[Pilot]" in mailoutbox[0].subject and agent.email in mailoutbox[0].body


def test_ideas_never_block_and_are_not_emailed(
    agent, root_user, mailoutbox, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        _report(logged_in(agent), kind="idea", severity="blocking", text="Dark mode for the widget please")
    report = ProblemReport.objects.get()
    assert report.severity == ProblemReport.Severity.MINOR and not report.is_blocking
    assert Notification.objects.filter(user=root_user).count() == 1
    assert mailoutbox == []


def test_redirect_back_stays_on_this_site(agent):
    response = _report(logged_in(agent), page="https://evil.example/phish")
    assert response["Location"] == reverse("app:my_reports")
    response = _report(logged_in(agent), page="//evil.example/")
    assert response["Location"] == reverse("app:my_reports")


def test_empty_report_is_refused(agent):
    _report(logged_in(agent), text="")
    assert not ProblemReport.objects.exists()


def test_reports_are_rate_limited(agent):
    client = logged_in(agent)
    for _ in range(22):
        _report(client)
    assert ProblemReport.objects.count() == 20


def test_my_reports_shows_own_or_the_whole_company(company, other_company, owner, agent, make_user):
    colleague = make_user(company, "agent")
    outsider = make_user(other_company, "agent")
    for user, text in ((agent, "agent's own"), (colleague, "colleague's"), (outsider, "other company's")):
        feedback.create_report(user=user, kind="bug", severity="minor", text=text, page="/", browser="")
    page = logged_in(agent).get(reverse("app:my_reports")).content.decode()
    assert "agent&#x27;s own" in page and "colleague" not in page and "other company" not in page
    page = logged_in(owner).get(reverse("app:my_reports")).content.decode()
    assert "agent&#x27;s own" in page and "colleague&#x27;s" in page and "other company" not in page


def test_an_expired_company_can_still_report_and_read_help(company, owner):
    Company.objects.filter(pk=company.pk).update(status=Company.Status.EXPIRED)
    client = logged_in(owner)
    assert _report(client).status_code == 302
    assert ProblemReport.objects.count() == 1
    assert client.get(reverse("help:index")).status_code == 200


# --- Root: fix list -------------------------------------------------------------------------------
def test_root_answers_and_the_reporter_is_told(agent, root_user, django_capture_on_commit_callbacks):
    report = feedback.create_report(
        user=agent, kind="bug", severity="blocking", text="Cannot send", page="/", browser=""
    )
    client = logged_in(root_user)
    page = client.get(reverse("root:feedback")).content.decode()
    assert "Cannot send" in page
    url = reverse("root:feedback_detail", args=[report.public_id])
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url, {"status": "fixed", "reply": "Fixed in today's update, sorry!"})
    assert response.status_code == 302
    report.refresh_from_db()
    assert report.status == "fixed" and report.fixed_at and report.answered_by == root_user
    note = Notification.objects.get(user=agent, kind="feedback")
    assert note.title == "Your report: Fixed" and note.link == reverse("app:my_reports")
    assert "Fixed in today" in logged_in(agent).get(reverse("app:my_reports")).content.decode()
    # Saving without a change tells nobody again.
    client.post(url, {"status": "fixed", "reply": "Fixed in today's update, sorry!"})
    assert Notification.objects.filter(user=agent, kind="feedback").count() == 1


def test_fix_list_and_pilot_need_their_permission(agent):
    report = feedback.create_report(
        user=agent, kind="bug", severity="minor", text="x" * 10, page="/", browser=""
    )
    client = logged_in(_support())
    assert client.get(reverse("root:feedback")).status_code == 403
    assert client.get(reverse("root:feedback_detail", args=[report.public_id])).status_code == 403
    assert client.get(reverse("root:pilot")).status_code == 403
    assert logged_in(agent).get(reverse("root:feedback")).status_code == 403


# --- The pilot clock -----------------------------------------------------------------------------
def _ago(days):
    return timezone.now() - timedelta(days=days)


def _bug(company, user, *, created, status="new", fixed=None, severity="blocking", kind="bug"):
    report = ProblemReport.objects.create(
        company=company,
        reported_by=user,
        kind=kind,
        severity=severity,
        text="t",
        status=status,
        fixed_at=fixed,
    )
    ProblemReport.objects.filter(pk=report.pk).update(created_at=created)
    return report


def _messages(company, n=3):
    from apps.channels.models import ChannelAccount
    from apps.crm.models import Contact
    from apps.inbox.models import Conversation, Message

    channel = ChannelAccount.objects.create(company=company, type="telegram", name="Bot")
    contact = Contact.objects.create(company=company, full_name="Pilot customer")
    conversation = Conversation.objects.create(company=company, channel_account=channel, contact=contact)
    for _ in range(n):
        Message.objects.create(
            company=company,
            conversation=conversation,
            channel_account=channel,
            direction="out",
            sender_type="agent",
        )


def test_the_clock_restarts_when_a_blocking_bug_is_fixed(company, owner):
    pilot = Pilot.objects.create(company=company, started_on=timezone.localdate() - timedelta(days=20))
    _messages(company)
    state = feedback.pilot_state(pilot)
    assert state.day == 21 and state.clean_days == 20 and state.passed

    bug = _bug(company, owner, created=_ago(10))
    state = feedback.pilot_state(pilot)
    assert (
        state.open_blocking == 1 and state.clean_since is None and state.clean_days == 0 and not state.passed
    )

    bug.status, bug.fixed_at = "fixed", _ago(5)
    bug.save()
    state = feedback.pilot_state(pilot)
    assert state.clean_days == 5 and state.days_left == 9 and not state.passed

    # Small bugs, ideas and blocking reports closed as "no change" do not touch the clock.
    _bug(company, owner, created=_ago(2), severity="annoying")
    _bug(company, owner, created=_ago(2), kind="idea", severity="minor")
    _bug(company, owner, created=_ago(1), status="closed")
    assert feedback.pilot_state(pilot).clean_days == 5


def test_a_pilot_without_real_work_does_not_pass(company):
    pilot = Pilot.objects.create(company=company, started_on=timezone.localdate() - timedelta(days=30))
    state = feedback.pilot_state(pilot)
    assert state.clean_days >= 14 and state.messages == 0 and not state.passed


def test_launch_checklist(company, other_company, owner, settings):
    for c in (company, other_company):
        Pilot.objects.create(company=c, started_on=timezone.localdate() - timedelta(days=15))
        _messages(c)
    states = feedback.pilot_states()
    checklist = feedback.launch_checklist(states)
    assert [item["ok"] for item in checklist] == [True, True, False, False, True]
    RestoreDrill.objects.create(status=RestoreDrill.Status.PASSED)
    Backup.objects.create(status=Backup.Status.OK, uploaded=True)
    assert all(item["ok"] for item in feedback.launch_checklist(states))
    _bug(company, owner, created=_ago(0))
    checklist = feedback.launch_checklist(feedback.pilot_states())
    assert not checklist[0]["ok"] and not checklist[1]["ok"]


def test_pilot_page_add_end_remove(company, root_user):
    client = logged_in(root_user)
    assert client.get(reverse("root:pilot")).status_code == 200
    client.post(
        reverse("root:pilot_add"),
        {"company": company.pk, "started_on": "2026-12-01", "contact_person": "Rina"},
    )
    pilot = Pilot.objects.get(company=company)
    assert pilot.contact_person == "Rina" and pilot.added_by == root_user
    page = client.get(reverse("root:pilot")).content.decode()
    assert company.name in page and "Launch checklist" in page
    client.post(reverse("root:pilot_change", args=[company.public_id, "end"]))
    pilot.refresh_from_db()
    assert pilot.ended_on == timezone.localdate()
    client.post(reverse("root:pilot_change", args=[company.public_id, "end"]))  # resume
    pilot.refresh_from_db()
    assert pilot.ended_on is None
    client.post(reverse("root:pilot_change", args=[company.public_id, "remove"]))
    assert not Pilot.objects.exists()


# --- Help -----------------------------------------------------------------------------------------
def test_each_person_sees_the_guides_for_their_work(owner, agent, root_user):
    agent_client = logged_in(agent)
    page = agent_client.get(reverse("help:index")).content.decode()
    assert reverse("help:guide", args=["agent"]) in page and reverse("help:guide", args=["admin"]) not in page
    assert agent_client.get(reverse("help:guide", args=["agent"])).status_code == 200
    assert agent_client.get(reverse("help:guide", args=["admin"])).status_code == 404
    assert agent_client.get(reverse("help:guide", args=["root"])).status_code == 404
    owner_client = logged_in(owner)
    response = owner_client.get(reverse("help:guide", args=["admin"]))
    assert response.status_code == 200 and "Users, roles and teams" in response.content.decode()
    root_client = logged_in(root_user)
    assert root_client.get(reverse("help:guide", args=["root"])).status_code == 200
    assert root_client.get(reverse("help:guide", args=["agent"])).status_code == 404


def test_channels_guide_is_for_people_who_connect_channels(owner, agent, root_user):
    url = reverse("help:guide", args=["channels"])
    agent_client = logged_in(agent)
    assert not agent.can("settings.channels")
    assert url not in agent_client.get(reverse("help:index")).content.decode()
    assert agent_client.get(url).status_code == 404
    owner_client = logged_in(owner)
    assert url in owner_client.get(reverse("help:index")).content.decode()
    page = owner_client.get(url).content.decode()
    for heading in ("Website chat", "Email", "SMS", "WhatsApp", "Messenger", "Instagram", "Telegram"):
        assert f">{heading}</h2>" in page, heading
    # Lists indented by 2 nest, and no list item is swallowed into the paragraph before it.
    assert "<li><em>Connected</em>: it works.</li>" in page and "\n- <strong>" not in page
    root_client = logged_in(root_user)
    assert "For the platform team" in root_client.get(url).content.decode()
    owner.language = "bn"
    owner.save(update_fields=["language"])
    owner_client.cookies["django_language"] = "bn"
    assert "চ্যানেল যুক্ত করা" in owner_client.get(url).content.decode()


def test_guides_in_bangla(agent):
    client = logged_in(agent)
    client.cookies["django_language"] = "bn"
    agent.language = "bn"
    agent.save(update_fields=["language"])
    html = client.get(reverse("help:guide", args=["agent"])).content.decode()
    assert "এজেন্টদের জন্য গাইড" in html or "ইনবক্স" in html


def test_guide_html_is_cleaned(tmp_path):
    from apps.help.views import _render

    page = tmp_path / "x.md"
    page.write_text(
        "## Title\n\n<script>alert(1)</script>\n\n[bad](javascript:alert(1)) <img src=x onerror=alert(1)>\n",
        encoding="utf-8",
    )
    html, toc = _render(str(page), page.stat().st_mtime)
    assert (
        "<script" not in html and "javascript:" not in html and "onerror" not in html and "<img" not in html
    )
    assert '<h2 id="title">Title</h2>' in html and 'href="#title"' in toc


def test_every_guide_exists_in_both_languages():
    from apps.help.views import GUIDES, GUIDES_DIR

    for guide in GUIDES:
        for language in ("en", "bn"):
            assert (GUIDES_DIR / language / f"{guide.slug}.md").exists(), (language, guide.slug)
