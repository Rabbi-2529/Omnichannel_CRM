"""Phase 4: contacts, accounts, tasks, timeline, import, export, duplicates and merge.

Done when: contacts import in the background with no timeout (the 50,000-row run is timed on the
dev database, see docs/PHASE_4.md); duplicates by phone/email are found.
"""

import csv
import io
from datetime import timedelta

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from apps.accounts.models import User
from apps.core.models import AuditLog
from apps.crm import imports, services
from apps.crm.models import Account, Activity, Contact, ContactIdentity, ContactImport, Segment, Tag, Task
from apps.notifications.models import Notification

from .conftest import logged_in


@pytest.fixture
def manager(company, make_user):
    return make_user(company, "manager")


def _contact(company, name="Karim Ahmed", **kwargs):
    return Contact.objects.create(company=company, full_name=name, **kwargs)


def _messages(response):
    return [str(m) for m in response.wsgi_request._messages]


# --- Contacts ------------------------------------------------------------------------------------
def test_create_contact_stores_the_mobile_in_international_form(company, owner):
    tag = Tag.objects.create(company=company, name="VIP")
    response = logged_in(owner).post(
        reverse("app:contact_create"),
        {
            "full_name": "Karim Ahmed",
            "mobile": "01711-223344",
            "email": "Karim@Example.TEST",
            "lifecycle_stage": "lead",
            "tags": [tag.pk],
        },
    )
    assert response.status_code == 302
    contact = Contact.objects.get(company=company)
    assert contact.mobile == "+8801711223344"
    assert contact.email == "karim@example.test"
    assert list(contact.tags.all()) == [tag]
    assert contact.activities.filter(data__event="contact_created").exists()


def test_a_wrong_mobile_number_is_refused(company, owner):
    response = logged_in(owner).post(
        reverse("app:contact_create"), {"full_name": "X", "mobile": "12ab", "lifecycle_stage": "lead"}
    )
    assert response.status_code == 200
    assert not Contact.objects.filter(company=company).exists()


def test_saving_a_duplicate_warns_but_saves(company, owner):
    _contact(company, mobile="+8801711223344")
    response = logged_in(owner).post(
        reverse("app:contact_create"),
        {"full_name": "K. Ahmed", "mobile": "+880 1711 223344", "lifecycle_stage": "lead"},
    )
    assert response.status_code == 302
    assert Contact.objects.filter(company=company).count() == 2
    assert any("same mobile" in text for text in _messages(response))


def test_contact_limit_of_the_plan(company, owner):
    company.limit_overrides = {"max_contacts": 1}
    company.save(update_fields=["limit_overrides"])
    _contact(company)
    response = logged_in(owner).post(
        reverse("app:contact_create"), {"full_name": "One too many", "lifecycle_stage": "lead"}
    )
    assert response.status_code == 200
    assert Contact.objects.filter(company=company).count() == 1


def test_account_from_another_company_cannot_be_chosen(company, other_company, owner):
    theirs = Account.objects.create(company=other_company, name="Theirs")
    response = logged_in(owner).post(
        reverse("app:contact_create"),
        {"full_name": "X", "lifecycle_stage": "lead", "account": str(theirs.public_id)},
    )
    assert response.status_code == 200
    assert not Contact.objects.filter(company=company).exists()


def test_lookups_only_show_my_company(company, other_company, owner):
    _contact(company, name="Karim Mine")
    _contact(other_company, name="Karim Theirs")
    Account.objects.create(company=other_company, name="Karim Traders")
    client = logged_in(owner)
    contacts = client.get(reverse("app:contact_lookup"), {"q": "karim"}).json()["results"]
    accounts = client.get(reverse("app:account_lookup"), {"q": "karim"}).json()["results"]
    assert [r["text"] for r in contacts] == ["Karim Mine"]
    assert accounts == []


def test_contact_list_table_search_and_filters(company, owner):
    vip = Tag.objects.create(company=company, name="VIP")
    a = _contact(company, "Karim Ahmed", mobile="+8801711223344", lifecycle_stage="customer")
    a.tags.add(vip)
    _contact(company, "Nusrat Jahan", email="nusrat@example.test")
    client = logged_in(owner)
    url = reverse("app:contacts")
    ajax = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}

    def found(**params):
        data = client.get(url, {"draw": 1, "start": 0, "length": 10, **params}, **ajax).json()
        return data["recordsFiltered"]

    assert found() == 2
    assert found(**{"search[value]": "01711223344"}) == 1  # local form finds the +880 number
    assert found(**{"search[value]": "nusrat@"}) == 1
    assert found(stage="customer") == 1
    assert found(tag=str(vip.public_id)) == 1
    assert found(owner="none") == 2


def test_agent_cannot_delete_or_export(company, make_user):
    agent = make_user(company, "agent")
    contact = _contact(company)
    client = logged_in(agent)
    assert client.post(reverse("app:contact_delete", args=[contact.public_id])).status_code == 403
    assert client.get(reverse("app:contacts_export")).status_code == 403
    contact.refresh_from_db()
    assert contact.deleted_at is None


def test_delete_is_soft_and_audited(company, owner):
    contact = _contact(company)
    logged_in(owner).post(reverse("app:contact_delete", args=[contact.public_id]))
    contact.refresh_from_db()
    assert contact.deleted_at is not None
    assert not Contact.objects.for_company(company).alive().exists()
    assert AuditLog.objects.filter(action="contacts.deleted", company=company).exists()


# --- Bulk actions ---------------------------------------------------------------------------------
def test_bulk_tag_owner_and_stage(company, other_company, owner, manager):
    mine = [_contact(company, f"Mine {i}") for i in range(3)]
    theirs = _contact(other_company, "Theirs")
    tag = Tag.objects.create(company=company, name="Hot")
    client = logged_in(owner)
    ids = ",".join(str(c.public_id) for c in [*mine[:2], theirs])
    url = reverse("app:contacts_bulk")

    client.post(url, {"action": "tag", "ids": ids, "tags": [str(tag.public_id)]})
    client.post(url, {"action": "owner", "ids": ids, "owner": str(manager.public_id)})
    client.post(url, {"action": "stage", "ids": ids, "stage": "customer"})

    assert set(tag.contacts.all()) == set(mine[:2])
    assert set(Contact.objects.filter(owner=manager)) == set(mine[:2])
    assert Contact.objects.filter(lifecycle_stage="customer").count() == 2
    theirs.refresh_from_db()
    assert theirs.owner is None and theirs.lifecycle_stage == "lead"


def test_bulk_delete_everything_that_matches_the_filters(company, owner):
    for i in range(3):
        _contact(company, f"Lead {i}")
    keep = _contact(company, "A customer", lifecycle_stage="customer")
    logged_in(owner).post(
        reverse("app:contacts_bulk"), {"action": "delete", "select_all": "1", "filters": "stage=lead"}
    )
    assert list(Contact.objects.for_company(company).alive()) == [keep]


# --- Saved views ---------------------------------------------------------------------------------
def test_saved_view_keeps_the_filters(company, owner):
    _contact(company, "A", lifecycle_stage="customer")
    _contact(company, "B")
    client = logged_in(owner)
    client.post(reverse("app:segment_save"), {"name": "Customers", "is_shared": "on", "stage": "customer"})
    segment = Segment.objects.get(company=company)
    assert segment.filters == {"stage": "customer"}
    data = client.get(
        reverse("app:contacts"),
        {"draw": 1, "start": 0, "length": 10, "segment": str(segment.public_id)},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    ).json()
    assert data["recordsFiltered"] == 1


# --- Export --------------------------------------------------------------------------------------
def test_export_csv_is_audited_and_safe_for_spreadsheets(company, owner):
    _contact(company, "=HYPERLINK(evil)", mobile="+8801711223344")
    response = logged_in(owner).get(reverse("app:contacts_export"))
    assert response.status_code == 200
    body = b"".join(response.streaming_content).decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[1][0] == "'=HYPERLINK(evil)"  # a formula is turned into text
    assert "+8801711223344" in body
    entry = AuditLog.objects.get(action="contacts.exported", company=company)
    assert entry.changes["count"] == 1


def test_export_xlsx(company, owner):
    _contact(company, "Karim")
    response = logged_in(owner).get(reverse("app:contacts_export"), {"format": "xlsx"})
    assert response.status_code == 200
    content = b"".join(response.streaming_content) if response.streaming else response.content
    sheet = load_workbook(io.BytesIO(content)).active
    assert sheet.cell(row=2, column=1).value == "Karim"


# --- Duplicates and merge -------------------------------------------------------------------------
def test_duplicates_are_found_by_phone_and_email(company):
    _contact(company, "A", mobile="+8801711223344")
    _contact(company, "B", mobile="+8801711223344")
    _contact(company, "C", email="same@example.test")
    _contact(company, "D", email="same@example.test")
    _contact(company, "E", mobile="+8801811223344", email="other@example.test")
    groups = services.duplicate_groups(company)
    assert {(g["field"], g["value"], g["count"]) for g in groups} == {
        ("mobile", "+8801711223344", 2),
        ("email", "same@example.test", 2),
    }
    assert services.duplicates_count(company) == 2


def test_merge_keeps_one_contact_with_everything(company, owner):
    keep = _contact(company, "Karim Ahmed", mobile="+8801711223344")
    other = _contact(company, "K. Ahmed", mobile="+8801711223344", email="karim@example.test")
    tag = Tag.objects.create(company=company, name="VIP")
    other.tags.add(tag)
    ContactIdentity.objects.create(company=company, contact=other, channel_type="telegram", external_id="77")
    Task.objects.create(company=company, title="Call", contact=other)
    Activity.objects.create(company=company, contact=other, kind="note", body="Old note")

    response = logged_in(owner).post(
        reverse("app:contacts_merge"),
        {"ids": [str(keep.public_id), str(other.public_id)], "primary": str(keep.public_id)},
    )
    assert response.status_code == 302
    keep.refresh_from_db()
    other.refresh_from_db()
    assert keep.email == "karim@example.test"  # filled from the other
    assert list(keep.tags.all()) == [tag]
    assert keep.identities.count() == 1 and keep.tasks.count() == 1
    assert keep.activities.filter(body="Old note").exists()
    assert other.deleted_at is not None and other.merged_into == keep
    assert services.duplicates_count(company) == 0
    assert AuditLog.objects.filter(action="contacts.merged", company=company).exists()


# --- Timeline -------------------------------------------------------------------------------------
def test_call_on_the_timeline_sets_last_contacted(company, owner):
    contact = _contact(company)
    logged_in(owner).post(
        reverse("app:contact_activity_add", args=[contact.public_id]),
        {"kind": "call", "body": "Wants a quote", "direction": "out", "minutes": "7"},
    )
    contact.refresh_from_db()
    call = contact.activities.get(kind="call")
    assert call.data == {"direction": "out", "minutes": 7} and call.user == owner
    assert contact.last_contacted_at is not None


def test_agent_cannot_remove_a_colleagues_note(company, owner, make_user):
    contact = _contact(company)
    note = Activity.objects.create(company=company, contact=contact, kind="note", body="Owner's", user=owner)
    agent = make_user(company, "agent")
    logged_in(agent).post(reverse("app:activity_delete", args=[note.public_id]))
    assert Activity.objects.filter(pk=note.pk).exists()


# --- Tasks ---------------------------------------------------------------------------------------
def test_task_for_a_colleague_notifies_them(company, owner, make_user, django_capture_on_commit_callbacks):
    agent = make_user(company, "agent")
    contact = _contact(company)
    due = (timezone.localtime() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    with django_capture_on_commit_callbacks(execute=True):
        response = logged_in(owner).post(
            reverse("app:task_create"),
            {
                "title": "Call about the renewal",
                "assigned_to": agent.pk,
                "contact": str(contact.public_id),
                "due_at": due,
                "priority": "high",
            },
        )
    assert response.status_code == 302
    task = Task.objects.get(company=company)
    assert task.assigned_to == agent and task.created_by == owner
    assert Notification.objects.filter(user=agent, kind="task").exists()
    assert [m.to for m in mail.outbox] == [[agent.email]]
    assert contact.activities.filter(data__event="task_created").exists()


def test_agents_see_only_their_tasks(company, owner, make_user):
    agent = make_user(company, "agent")
    others = Task.objects.create(company=company, title="Not yours", assigned_to=owner, created_by=owner)
    mine = Task.objects.create(company=company, title="Yours", assigned_to=agent, created_by=owner)
    client = logged_in(agent)
    assert client.get(reverse("app:task_detail", args=[others.public_id])).status_code == 404
    assert client.get(reverse("app:task_detail", args=[mine.public_id])).status_code == 200
    data = client.get(
        reverse("app:tasks"),
        {"draw": 1, "start": 0, "length": 10, "view": "all", "status": "any"},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    ).json()
    assert data["recordsFiltered"] == 1


def test_done_and_open_again(company, owner):
    contact = _contact(company)
    task = Task.objects.create(company=company, title="Send quote", assigned_to=owner, contact=contact)
    client = logged_in(owner)
    client.post(reverse("app:task_toggle", args=[task.public_id]), {"done": "1"})
    task.refresh_from_db()
    assert task.status == Task.Status.DONE and task.completed_by == owner
    client.post(reverse("app:task_toggle", args=[task.public_id]), {"done": "0"})
    task.refresh_from_db()
    assert task.status == Task.Status.OPEN and task.completed_at is None
    events = list(contact.activities.values_list("data__event", flat=True))
    assert "task_done" in events and "task_reopened" in events


def test_reminder_fires_once(company, owner, make_user, django_capture_on_commit_callbacks):
    agent = make_user(company, "agent")
    now = timezone.now()
    Task.objects.create(
        company=company, title="Follow up", assigned_to=agent, remind_at=now - timedelta(minutes=1)
    )
    Task.objects.create(company=company, title="Later", assigned_to=agent, remind_at=now + timedelta(hours=1))
    with django_capture_on_commit_callbacks(execute=True):
        assert services.send_due_reminders(now) == 1
        assert services.send_due_reminders(now) == 0
    assert Notification.objects.filter(user=agent, kind="reminder").count() == 1
    assert len(mail.outbox) == 1 and "Reminder" in mail.outbox[0].subject


def test_reminder_email_can_be_switched_off(company, make_user, django_capture_on_commit_callbacks):
    agent = make_user(company, "agent")
    agent.notification_prefs = {"email_task_reminder": False}
    agent.save(update_fields=["notification_prefs"])
    Task.objects.create(company=company, title="Follow up", assigned_to=agent, remind_at=timezone.now())
    with django_capture_on_commit_callbacks(execute=True):
        services.send_due_reminders()
    assert Notification.objects.filter(user=agent, kind="reminder").exists()
    assert mail.outbox == []


# --- Import --------------------------------------------------------------------------------------
def _csv(rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return SimpleUploadedFile("contacts.csv", out.getvalue().encode("utf-8"), content_type="text/csv")


def _run(company, user, upload, *, rule="skip", mapping=None, tags=(), stage="lead"):
    record = imports.start_import(company, upload, by=user)
    if mapping is not None:
        record.mapping = mapping
    record.duplicate_rule = rule
    record.options = {"tag_ids": [t.pk for t in tags], "owner_id": None, "stage": stage}
    record.status = ContactImport.Status.QUEUED
    record.save()
    return imports.run_import(record.pk)


def test_import_guesses_columns_and_skips_duplicates(company, owner):
    _contact(company, "Already here", mobile="+8801711000001")
    upload = _csv(
        [
            ["Name", "Phone", "Email", "Company", "Tags", "Notes"],
            ["Karim", "01711000001", "", "Rahman Traders", "VIP", ""],  # already a contact: skipped
            [
                "Nusrat",
                "01811000002",
                "nusrat@example.test",
                "Rahman Traders",
                "VIP, Dhaka",
                "Met at the fair",
            ],
            ["Tanvir", "01911000003", "", "", "", ""],
            ["Twin of Tanvir", "+8801911000003", "", "", "", ""],  # same mobile as the row above
            ["Broken", "12ab", "", "", "", ""],
            ["", "", "", "", "", ""],  # empty row: ignored
        ]
    )
    record = _run(company, owner, upload)
    assert record.status == ContactImport.Status.DONE
    assert (record.created_count, record.skipped_count, record.failed_count) == (2, 2, 1)
    nusrat = Contact.objects.get(company=company, full_name="Nusrat")
    assert nusrat.mobile == "+8801811000002" and nusrat.source == Contact.Source.IMPORT
    assert nusrat.account.name == "Rahman Traders"
    assert set(nusrat.tags.values_list("name", flat=True)) == {"VIP", "Dhaka"}
    assert nusrat.activities.filter(kind="note", body="Met at the fair").exists()
    assert Account.objects.filter(company=company).count() == 1
    # The rows that were not imported come back as a CSV with the reason.
    errors = record.error_file.open("rb").read().decode("utf-8-sig")
    assert "Broken" in errors and "12ab" in errors
    assert AuditLog.objects.filter(action="contacts.imported", company=company).exists()


def test_import_update_rule_fills_the_existing_contact(company, owner):
    existing = _contact(company, "Karim", mobile="+8801711000001")
    upload = _csv([["Name", "Mobile", "Email"], ["Karim Ahmed", "01711000001", "karim@example.test"]])
    record = _run(company, owner, upload, rule="update")
    existing.refresh_from_db()
    assert record.updated_count == 1 and record.created_count == 0
    assert existing.email == "karim@example.test" and existing.full_name == "Karim Ahmed"


def test_import_create_rule_keeps_duplicates(company, owner):
    _contact(company, "Karim", mobile="+8801711000001")
    upload = _csv([["Name", "Mobile"], ["Karim again", "01711000001"]])
    record = _run(company, owner, upload, rule="create")
    assert record.created_count == 1
    assert services.duplicates_count(company) == 1  # now shown on the Duplicates page


def test_import_xlsx(company, owner):
    book = Workbook()
    sheet = book.active
    sheet.append(["Full name", "Mobile number", "Email address"])
    sheet.append(["Sadia", 1711000009, "sadia@example.test"])  # Excel keeps numbers as numbers
    data = io.BytesIO()
    book.save(data)
    upload = SimpleUploadedFile("contacts.xlsx", data.getvalue())
    record = _run(company, owner, upload)
    assert record.created_count == 1
    assert Contact.objects.get(company=company).mobile == "+8801711000009"


def test_import_stops_at_the_plan_limit(company, owner):
    company.limit_overrides = {"max_contacts": 2}
    company.save(update_fields=["limit_overrides"])
    rows = [["Name", "Mobile"]] + [[f"P{i}", f"0171100000{i}"] for i in range(5)]
    record = _run(company, owner, _csv(rows))
    assert Contact.objects.filter(company=company).count() == 2
    assert record.failed_count == 3


def test_import_runs_many_rows_in_batches(company, owner):
    company.limit_overrides = {"max_contacts": 5000}
    company.save(update_fields=["limit_overrides"])
    rows = [["Name", "Mobile", "Email"]]
    rows += [[f"Person {i}", f"017{i:08d}", f"p{i}@example.test"] for i in range(2500)]
    rows += [["Twin", "01700000007", ""]]  # duplicate of row 7, found across batches
    record = _run(company, owner, _csv(rows))
    assert record.total_rows == 2501 and record.processed_rows == 2501
    assert record.created_count == 2500 and record.skipped_count == 1


def test_import_page_flow_queues_the_job(company, owner, django_capture_on_commit_callbacks):
    client = logged_in(owner)
    response = client.post(
        reverse("app:contact_imports"), {"file": _csv([["Name", "Mobile"], ["Karim", "01711000001"]])}
    )
    record = ContactImport.objects.get(company=company)
    assert response["Location"] == reverse("app:contact_import", args=[record.public_id])
    page = client.get(response["Location"])
    assert page.status_code == 200 and b"col_0" in page.content
    with django_capture_on_commit_callbacks(execute=True):  # Celery runs eagerly in tests
        client.post(
            response["Location"],
            {"col_0": "full_name", "col_1": "mobile", "duplicate_rule": "skip", "stage": "lead"},
        )
    record.refresh_from_db()
    assert record.status == ContactImport.Status.DONE
    assert Contact.objects.filter(company=company, mobile="+8801711000001").exists()


def test_only_csv_and_xlsx_are_accepted(company, owner):
    upload = SimpleUploadedFile("contacts.exe", b"MZ\x90\x00")
    response = logged_in(owner).post(reverse("app:contact_imports"), {"file": upload})
    assert response.status_code == 200
    assert not ContactImport.objects.exists()


# --- Accounts -----------------------------------------------------------------------------------
def test_deleting_an_account_keeps_its_contacts(company, owner):
    account = Account.objects.create(company=company, name="Rahman Traders")
    contact = _contact(company, account=account)
    logged_in(owner).post(reverse("app:account_delete", args=[account.public_id]))
    contact.refresh_from_db()
    assert contact.account is None and contact.deleted_at is None
    assert not Account.objects.filter(pk=account.pk).exists()


def test_deactivated_users_are_not_offered_as_owners(company, owner, make_user):
    gone = make_user(company, "agent", status=User.Status.INACTIVE)
    response = logged_in(owner).get(reverse("app:contact_create"))
    assert gone.full_name not in response.content.decode()
