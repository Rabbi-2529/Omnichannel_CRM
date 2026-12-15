"""Phase 12 operations: company data export, encrypted backups, restore drills, monitoring alerts,
the root System page and removing a purged company's files."""

import csv
import io
import json
import os
import shutil
import tarfile
import zipfile
from datetime import timedelta
from unittest import mock

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.urls import reverse
from django.utils import timezone

from apps.companies.models import Company
from apps.core import platform
from apps.core.models import AuditLog
from apps.crm.models import Contact
from apps.notifications.models import Notification
from apps.ops import backups, exports, monitor, streamcrypt
from apps.ops.models import Alert, Backup, DataExport, RestoreDrill
from apps.rbac.services import get_or_create_root_roles

from .conftest import logged_in

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("no_root_2fa")]

KEY = streamcrypt.new_key()


# --- Stream encryption --------------------------------------------------------------------------
def _seal(data: bytes, key: bytes) -> bytes:
    out = io.BytesIO()
    writer = streamcrypt.EncryptingWriter(out, key)
    for start in range(0, len(data), 300_000):
        writer.write(data[start : start + 300_000])
    writer.close()
    return out.getvalue()


def _open(sealed: bytes, key: bytes) -> bytes:
    reader = streamcrypt.DecryptingReader(io.BytesIO(sealed), key)
    return b"".join(iter(lambda: reader.read(65536), b""))


@pytest.mark.parametrize("size", [0, 1, streamcrypt.CHUNK, streamcrypt.CHUNK + 1, 2 * streamcrypt.CHUNK + 5])
def test_encryption_round_trip(size):
    key = streamcrypt.load_key(KEY)
    data = os.urandom(size)
    sealed = _seal(data, key)
    if size >= 64:  # a single byte can be in the sealed file by chance
        assert data[:64] not in sealed
    assert _open(sealed, key) == data


def test_changed_cut_extended_or_reordered_backups_are_refused():
    key = streamcrypt.load_key(KEY)
    sealed = _seal(os.urandom(2 * streamcrypt.CHUNK + 10), key)
    header = len(streamcrypt.MAGIC) + 7
    first_len = int.from_bytes(sealed[header : header + 4], "big") + 4
    flipped = bytearray(sealed)
    flipped[header + 100] ^= 1
    chunks_swapped = (
        sealed[:header]
        + sealed[header + first_len : header + 2 * first_len]
        + sealed[header : header + first_len]
        + sealed[header + 2 * first_len :]
    )
    for bad in (
        bytes(flipped),  # one bit changed
        sealed[:-1],  # cut off
        sealed[: header + first_len],  # whole last chunks missing: no chunk is flagged as the last
        sealed + b"more",  # extended
        chunks_swapped,  # reordered
        b"not a backup at all",
    ):
        with pytest.raises(streamcrypt.DecryptError):
            _open(bad, key)
    with pytest.raises(streamcrypt.DecryptError):
        _open(sealed, streamcrypt.load_key(streamcrypt.new_key()))  # wrong key


def test_bad_keys_are_refused():
    for bad in ("", "short", "!!!not base64!!!"):
        with pytest.raises(streamcrypt.BackupKeyError):
            streamcrypt.load_key(bad)


# --- Company data export ------------------------------------------------------------------------
@pytest.fixture
def chat(company, owner):
    from apps.channels.models import ChannelAccount
    from apps.inbox.models import Attachment, Conversation, Message

    channel = ChannelAccount.objects.create(company=company, type="telegram", name="Bot")
    contact = Contact.objects.create(company=company, full_name="রহিম উদ্দিন", mobile="+8801711000001")
    conversation = Conversation.objects.create(company=company, channel_account=channel, contact=contact)
    message = Message.objects.create(
        company=company,
        conversation=conversation,
        channel_account=channel,
        direction="in",
        sender_type="contact",
        body="দাম কত?",
    )
    attachment = Attachment.objects.create(
        company=company, message=message, mime_type="image/png", size=12, original_name="photo.png"
    )
    attachment.file.save("photo.png", ContentFile(b"\x89PNG\r\n\x1a\nDATA"))
    return conversation


def _zip(export: DataExport) -> zipfile.ZipFile:
    export.refresh_from_db()
    with export.file.open("rb") as fh:
        return zipfile.ZipFile(io.BytesIO(fh.read()))


def test_owner_exports_everything_of_their_company_only(
    company, other_company, owner, chat, django_capture_on_commit_callbacks
):
    Contact.objects.create(company=other_company, full_name="Not yours", mobile="+8801999999999")
    Contact.objects.create(company=company, full_name="Gone", deleted_at=timezone.now())
    client = logged_in(owner)
    assert client.get(reverse("app:settings_data")).status_code == 200
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("app:settings_data"), {"files": "1"})
    assert response.status_code == 302
    export = DataExport.objects.get(company=company)
    assert export.status == DataExport.Status.READY and export.size > 0
    assert export.expires_at - export.finished_at == timedelta(days=exports.KEEP_DAYS)
    archive = _zip(export)
    names = set(archive.namelist())
    assert {"contacts.csv", "messages.jsonl", "users.csv", "company.json", "README.txt"} <= names
    contacts = archive.read("contacts.csv").decode("utf-8")
    assert contacts.startswith("﻿")  # Excel shows Bangla
    rows = list(csv.DictReader(io.StringIO(contacts[1:])))
    assert [r["name"] for r in rows] == ["রহিম উদ্দিন"]  # not the deleted one, not the other company's
    message = json.loads(archive.read("messages.jsonl").decode().splitlines()[0])
    assert message["text"] == "দাম কত?" and message["files"][0]["name"] == "photo.png"
    assert archive.read(message["files"][0]["path"]) == b"\x89PNG\r\n\x1a\nDATA"
    users = archive.read("users.csv").decode("utf-8-sig")
    assert owner.email in users and owner.password not in users
    assert json.loads(archive.read("company.json"))["counts"]["contacts"] == 1
    # Told in the bell; download works and is counted and logged.
    assert Notification.objects.filter(user=owner, kind="export").exists()
    response = client.get(reverse("app:settings_data_download", args=[export.public_id]))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/zip"
    assert "attachment" in response["Content-Disposition"]
    assert b"".join(response.streaming_content)[:2] == b"PK"
    export.refresh_from_db()
    assert export.downloads == 1
    assert AuditLog.objects.filter(action="company.export_downloaded", company=company).exists()
    assert AuditLog.objects.filter(action="company.export_requested", company=company).exists()


def test_export_without_files(company, owner, chat):
    export = DataExport.objects.create(company=company, requested_by=owner, include_files=False)
    exports.run(export.pk)
    archive = _zip(export)
    assert not [n for n in archive.namelist() if n.startswith("files/")]
    message = json.loads(archive.read("messages.jsonl").decode().splitlines()[0])
    assert "path" not in message["files"][0] and message["files"][0]["name"] == "photo.png"


def test_one_export_at_a_time(company, owner):
    with mock.patch("apps.ops.tasks.build_export.delay"):
        exports.request_export(company, by=owner)
        with pytest.raises(exports.ExportBusy):
            exports.request_export(company, by=owner)


def test_only_the_owner_exports_by_default(company, make_user):
    admin = make_user(company, "admin")
    assert logged_in(admin).get(reverse("app:settings_data")).status_code == 403
    assert logged_in(admin).post(reverse("app:settings_data")).status_code == 403
    assert not DataExport.objects.exists()


def test_an_expired_company_can_still_take_its_data(company, owner):
    Company.objects.filter(pk=company.pk).update(status=Company.Status.EXPIRED)
    assert logged_in(owner).get(reverse("app:settings_data")).status_code == 200


def test_failed_export_is_shown_and_can_be_asked_again(company, owner):
    export = DataExport.objects.create(company=company, requested_by=owner)
    with mock.patch("apps.ops.exports._contacts", side_effect=RuntimeError("disk full")):
        assert exports.run(export.pk) == DataExport.Status.FAILED
    export.refresh_from_db()
    assert export.error == "disk full"
    assert Notification.objects.filter(user=owner, title__contains="failed").exists()
    with mock.patch("apps.ops.tasks.build_export.delay"):
        exports.request_export(company, by=owner)  # not busy any more


def test_old_exports_lose_their_file(company, owner):
    export = DataExport.objects.create(
        company=company, status=DataExport.Status.READY, expires_at=timezone.now()
    )
    export.file.save("x.zip", ContentFile(b"PK"))
    name = export.file.name
    stuck = DataExport.objects.create(company=company)
    DataExport.objects.filter(pk=stuck.pk).update(created_at=timezone.now() - timedelta(hours=13))
    exports.purge_expired()
    export.refresh_from_db()
    assert export.status == DataExport.Status.EXPIRED and not export.file
    assert not storages["private"].exists(name)
    assert DataExport.objects.get(pk=stuck.pk).status == DataExport.Status.FAILED
    assert (
        logged_in(owner).get(reverse("app:settings_data_download", args=[export.public_id])).status_code
        == 404
    )


def test_root_exports_a_company_before_closing_it(
    company, root_user, chat, django_capture_on_commit_callbacks
):
    client = logged_in(root_user)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reverse("root:company_status", args=[company.public_id]), {"action": "close", "export": "1"}
        )
    assert response.status_code == 302
    company.refresh_from_db()
    assert company.status == Company.Status.CLOSED
    export = DataExport.objects.get(company=company)
    assert export.by_root and export.is_ready
    page = client.get(reverse("root:company_detail", args=[company.public_id]))
    url = reverse("root:company_export_download", args=[company.public_id, export.public_id])
    assert url in page.content.decode()
    assert client.get(url).status_code == 200
    assert Notification.objects.filter(user=root_user, kind="export").exists()


def test_root_without_close_permission_cannot_export(company, other_company):
    from apps.accounts.models import User

    support = User.objects.create_root_user(
        "support@platform.test", "Support", password="x", role=get_or_create_root_roles()["support"]
    )
    client = logged_in(support)
    assert client.post(reverse("root:company_export", args=[company.public_id])).status_code == 403
    export = DataExport.objects.create(company=company, status=DataExport.Status.READY)
    export.file.save("a.zip", ContentFile(b"PK"))
    assert (
        client.get(
            reverse("root:company_export_download", args=[company.public_id, export.public_id])
        ).status_code
        == 403
    )
    # The right company in the address is needed too.
    root = User.objects.create_root_user(
        "r2@platform.test", "R2", password="x", role=get_or_create_root_roles()["super_admin"]
    )
    wrong = reverse("root:company_export_download", args=[other_company.public_id, export.public_id])
    assert logged_in(root).get(wrong).status_code == 404


def test_purge_removes_a_companys_files_too(company, owner, chat, django_capture_on_commit_callbacks):
    from apps.companies.services import purge_closed_companies
    from apps.inbox.models import Attachment

    private = storages["private"]
    attachment_name = Attachment.objects.get(company=company).file.name
    export = DataExport.objects.create(company=company, status=DataExport.Status.READY)
    export.file.save("e.zip", ContentFile(b"PK"))
    export_name = export.file.name
    keep = private.save("inbox/999999/keep.txt", ContentFile(b"another company's"))
    assert private.exists(attachment_name) and private.exists(export_name)
    Company.objects.filter(pk=company.pk).update(
        status=Company.Status.CLOSED,
        closed_at=timezone.now() - timedelta(days=platform.value("closed_retention_days") + 1),
    )
    with django_capture_on_commit_callbacks(execute=True):
        assert purge_closed_companies() == ["Alpha Ltd"]
    assert not private.exists(attachment_name) and not private.exists(export_name)
    assert private.exists(keep)


# --- Backups and restore drills -----------------------------------------------------------------
@pytest.fixture
def backup_settings(settings, tmp_path):
    settings.BACKUP_ENCRYPTION_KEY = KEY
    settings.BACKUP_ENABLED = True
    settings.BACKUP_DIR = tmp_path / "backups"
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.PRIVATE_MEDIA_ROOT = tmp_path / "private"
    (tmp_path / "media" / "company_logos").mkdir(parents=True)
    (tmp_path / "media" / "company_logos" / "logo.png").write_bytes(b"logo")
    (tmp_path / "private" / "inbox" / "1").mkdir(parents=True)
    (tmp_path / "private" / "inbox" / "1" / "a.pdf").write_bytes(b"%PDF-1.7 ...")
    (tmp_path / "private" / "exports" / "1").mkdir(parents=True)
    (tmp_path / "private" / "exports" / "1" / "temporary.zip").write_bytes(b"PK")  # left out
    settings.BACKUP_UPLOAD_COMMAND = ""
    settings.BACKUP_PRUNE_COMMAND = ""
    return settings


def _fake_dump(target):
    target.write_bytes(b"PGDMP fake dump")
    return {"crm_contact": 3, "accounts_user": 2}


def test_backup_is_encrypted_and_has_a_manifest(backup_settings, tmp_path):
    with mock.patch("apps.ops.backups._dump", side_effect=_fake_dump):
        backup = backups.run_backup(trigger="command")
    assert backup.status == Backup.Status.OK, backup.error
    path = backup_settings.BACKUP_DIR / backup.file_name
    raw = path.read_bytes()
    assert raw.startswith(streamcrypt.MAGIC) and b"PGDMP" not in raw and b"logo" not in raw
    assert backup.sha256 == backups._sha256(path) and backup.size == len(raw)
    assert not list(backup_settings.BACKUP_DIR.glob("*.part"))
    manifest, seen = backups._read_backup(path, tmp_path, streamcrypt.load_key(KEY))
    assert manifest["database"]["tables"] == {"crm_contact": 3, "accounts_user": 2}
    assert (
        manifest["files"]
        == seen
        == {"media": {"count": 1, "bytes": 4}, "private_media": {"count": 1, "bytes": 12}}
    )
    assert (tmp_path / "database.dump").read_bytes() == b"PGDMP fake dump"
    assert "ops" in manifest["migrations"]


def _sealed_archive(folder, trailer: bytes):
    """An encrypted backup in `folder` whose tar stream is followed by `trailer`."""
    folder.mkdir()
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w|") as tar:
        for name, data in (("database.dump", b"PGDMP fake dump" * 5000), ("manifest.json", b"{}")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    path = folder / "crm-test.tar.enc"
    path.write_bytes(_seal(plain.getvalue() + trailer, streamcrypt.load_key(KEY)))
    work = folder / "work"
    work.mkdir()
    return path, work


def test_drill_accepts_tar_padding_but_not_data_after_the_archive(tmp_path):
    # Zero padding the tar reader left unread is part of a good backup (it made drills fail at
    # random, depending on where the encrypted chunks split the archive).
    path, work = _sealed_archive(tmp_path / "padded", b"\0" * tarfile.RECORDSIZE)
    manifest, _seen = backups._read_backup(path, work, streamcrypt.load_key(KEY))
    assert manifest == {} and (work / "database.dump").stat().st_size == 15 * 5000
    path, work = _sealed_archive(tmp_path / "junk", b"\0" * 600 + b"junk")
    with pytest.raises(backups.BackupError, match="data after the archive"):
        backups._read_backup(path, work, streamcrypt.load_key(KEY))


def test_backup_is_copied_off_site_and_old_ones_removed(backup_settings, tmp_path):
    copies = tmp_path / "offsite"
    copies.mkdir()
    old = Backup.objects.create(status=Backup.Status.OK, file_name="crm-old.tar.enc")
    (backup_settings.BACKUP_DIR).mkdir(parents=True, exist_ok=True)
    (backup_settings.BACKUP_DIR / "crm-old.tar.enc").write_bytes(b"old")
    Backup.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=31))
    script = tmp_path / "copy.py"
    script.write_text(f"import shutil, sys; shutil.copy(sys.argv[1], r'{copies}')")
    import sys

    backup_settings.BACKUP_UPLOAD_COMMAND = f'"{sys.executable}" "{script}" {{path}}'
    with mock.patch("apps.ops.backups._dump", side_effect=_fake_dump):
        backup = backups.run_backup()
    assert backup.uploaded and not backup.upload_error
    assert (copies / backup.file_name).exists()
    old.refresh_from_db()
    assert old.status == Backup.Status.REMOVED
    assert not (backup_settings.BACKUP_DIR / "crm-old.tar.enc").exists()


def test_failed_upload_is_recorded(backup_settings):
    backup_settings.BACKUP_UPLOAD_COMMAND = "no-such-program-xyz {path}"
    with mock.patch("apps.ops.backups._dump", side_effect=_fake_dump):
        backup = backups.run_backup()
    assert backup.status == Backup.Status.OK and not backup.uploaded
    assert "not found" in backup.upload_error


def test_no_key_no_backup(backup_settings):
    backup_settings.BACKUP_ENCRYPTION_KEY = ""
    backup = backups.run_backup()
    assert backup.status == Backup.Status.FAILED and "BACKUP_ENCRYPTION_KEY" in backup.error
    assert not list(backup_settings.BACKUP_DIR.glob("*")) if backup_settings.BACKUP_DIR.exists() else True


def test_a_failing_dump_leaves_no_partial_file(backup_settings):
    with mock.patch("apps.ops.backups._dump", side_effect=backups.BackupError("pg_dump failed: no space")):
        backup = backups.run_backup()
    assert backup.status == Backup.Status.FAILED and backup.error == "pg_dump failed: no space"
    assert not list(backup_settings.BACKUP_DIR.glob("*"))


def test_drill_refuses_a_changed_file(backup_settings):
    with mock.patch("apps.ops.backups._dump", side_effect=_fake_dump):
        backup = backups.run_backup()
    path = backup_settings.BACKUP_DIR / backup.file_name
    data = bytearray(path.read_bytes())
    data[-5] ^= 1
    path.write_bytes(bytes(data))
    drill = backups.run_drill()
    assert drill.status == RestoreDrill.Status.FAILED and "checksum" in drill.error
    backup.sha256 = backups._sha256(path)  # even with a matching checksum the content is refused
    backup.save()
    drill = backups.run_drill()
    assert drill.status == RestoreDrill.Status.FAILED and "damaged" in drill.error


def test_drill_without_backup_fails_plainly(backup_settings):
    drill = backups.run_drill()
    assert drill.status == RestoreDrill.Status.FAILED and drill.error == "there is no backup to restore"


def _real_tools() -> bool:
    return bool(shutil.which("pg_dump") or os.environ.get("BACKUP_PG_PREFIX"))


@pytest.mark.skipif(not _real_tools(), reason="needs pg_dump/pg_restore (PATH or BACKUP_PG_PREFIX)")
@pytest.mark.django_db(transaction=True)
def test_real_backup_and_restore_drill(backup_settings, company, settings):
    """With the real PostgreSQL tools: dump, encrypt, restore into a scratch database, compare."""
    settings.BACKUP_PG_PREFIX = os.environ.get("BACKUP_PG_PREFIX", "")
    settings.BACKUP_PG_HOST = os.environ.get("BACKUP_PG_HOST", "")
    settings.BACKUP_PG_PORT = os.environ.get("BACKUP_PG_PORT", "")
    Contact.objects.create(company=company, full_name="Backed up")
    backup = backups.run_backup(trigger="command")
    assert backup.status == Backup.Status.OK, backup.error
    assert backup.manifest["database"]["tables"]["crm_contact"] == 1
    drill = backups.run_drill(backup=backup)
    assert drill.status == RestoreDrill.Status.PASSED, (drill.error, drill.details)
    assert drill.details["rows"] >= 1 and not drill.details.get("left_behind")


# --- Monitoring -----------------------------------------------------------------------------------
@pytest.fixture
def watcher(root_user):
    return root_user  # Super Admin: may see the System page


def _checks(**failing):
    checks = [
        monitor.Check("disk", "Disk space", True, "50%"),
        monitor.Check("worker:inbound", "Worker for inbound", True, "now", "critical"),
    ]
    for check in checks:
        if check.key in failing:
            check.ok, check.problem = False, failing[check.key]
    return checks


def test_alert_opens_once_and_closes_when_fixed(watcher, mailoutbox, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        monitor.apply(_checks(**{"worker:inbound": "No worker"}))
        monitor.apply(_checks(**{"worker:inbound": "No worker, still"}))  # not repeated
    alert = Alert.objects.get(key="worker:inbound")
    assert alert.is_open and alert.detail == "No worker, still" and alert.level == "critical"
    problems = Notification.objects.filter(user=watcher, title__startswith="Problem")
    assert problems.count() == 1
    assert len(mailoutbox) == 1 and "[System]" in mailoutbox[0].subject  # critical: also emailed
    with django_capture_on_commit_callbacks(execute=True):
        monitor.apply(_checks())
    alert.refresh_from_db()
    assert not alert.is_open
    assert Notification.objects.filter(user=watcher, title__startswith="Fixed").count() == 1
    with django_capture_on_commit_callbacks(execute=True):
        monitor.apply(_checks(**{"worker:inbound": "No worker again"}))
    assert Alert.objects.filter(key="worker:inbound").count() == 2  # a new alert for a new outage


def test_warnings_are_not_emailed_by_default(watcher, mailoutbox, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        monitor.apply(_checks(disk="Only 5% free"))
    assert Notification.objects.filter(user=watcher).count() == 1
    assert mailoutbox == []


def test_root_without_system_permission_is_not_told(db, django_capture_on_commit_callbacks):
    from apps.accounts.models import User

    support = User.objects.create_root_user(
        "s@platform.test", "Support", password="x", role=get_or_create_root_roles()["support"]
    )
    monitor.apply(_checks(disk="Only 5% free"))
    assert not Notification.objects.filter(user=support).exists()


def test_checks_see_stale_workers_queues_and_old_backups(settings):
    settings.BACKUP_ENABLED = True
    settings.BACKUP_UPLOAD_COMMAND = ""
    monitor.beat("default")
    monitor.beat("outbound")
    with mock.patch(
        "apps.ops.monitor._queue_lengths",
        return_value={"inbound": 900, "outbound": 0, "default": 0, "campaigns": 0, "imports": 0},
    ):
        checks = {c.key: c for c in monitor.run_checks()}
    assert checks["worker:default"].ok and checks["worker:outbound"].ok
    assert not checks["worker:inbound"].ok  # never beat
    assert not checks["queue:inbound"].ok and "900" in checks["queue:inbound"].problem
    assert checks["queue:outbound"].ok
    assert not checks["backup_age"].ok and not checks["drill_age"].ok and not checks["backup_offsite"].ok
    assert checks["database"].ok and checks["cache"].ok
    Backup.objects.create(status=Backup.Status.OK, uploaded=True)
    RestoreDrill.objects.create(status=RestoreDrill.Status.PASSED)
    settings.BACKUP_UPLOAD_COMMAND = "rclone copy {path} x:"
    with mock.patch("apps.ops.monitor._queue_lengths", return_value=None):
        checks = {c.key: c for c in monitor.run_checks()}
    assert checks["backup_age"].ok and checks["drill_age"].ok and checks["backup_offsite"].ok
    assert checks["queue:inbound"].ok and checks["queue:inbound"].value == "?"


def test_heartbeat_task_and_health(client):
    from apps.ops.tasks import heartbeat

    for queue in monitor.LIVE_QUEUES:
        heartbeat(queue)
    assert client.get("/health/").json()["workers"] == "ok"
    with mock.patch("apps.ops.monitor.heartbeat_age", return_value=monitor.HEARTBEAT_STALE + 1):
        response = client.get("/health/")
    assert response.status_code == 200 and response.json()["workers"] == "stale"


# --- The System page ------------------------------------------------------------------------------
def test_system_page(root_user):
    Alert.objects.create(key="disk", title="Disk space", detail="Only 5% free", level="warning")
    Backup.objects.create(status=Backup.Status.FAILED, error="pg_dump failed: boom")
    response = logged_in(root_user).get(reverse("root:system"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Only 5% free" in html and "pg_dump failed: boom" in html
    assert 'data-rt-refresh="root.system.changed"' in html


def test_system_page_needs_its_permission(db):
    from apps.accounts.models import User

    support = User.objects.create_root_user(
        "s2@platform.test", "Support", password="x", role=get_or_create_root_roles()["support"]
    )
    client = logged_in(support)
    assert client.get(reverse("root:system")).status_code == 403
    assert client.post(reverse("root:system_run", args=["backup"])).status_code == 403


def test_backup_button(root_user, settings):
    settings.BACKUP_ENCRYPTION_KEY = ""
    client = logged_in(root_user)
    with mock.patch("apps.ops.tasks.run_backup.delay") as run:
        client.post(reverse("root:system_run", args=["backup"]))
        assert not run.called  # no key: refused with a message
        settings.BACKUP_ENCRYPTION_KEY = KEY
        client.post(reverse("root:system_run", args=["backup"]))
        run.assert_called_once_with("root", root_user.pk)
    assert AuditLog.objects.filter(action="system.backup_started").exists()
    with mock.patch("apps.ops.tasks.run_drill.delay") as drill:
        client.post(reverse("root:system_run", args=["drill"]))
        assert not drill.called  # no good backup yet
    assert client.post(reverse("root:system_run", args=["other"])).status_code == 404


# --- Load test data ----------------------------------------------------------------------------------
def test_loadtest_seed_makes_logged_in_agents_and_removes_everything(tmp_path, plan):
    import json

    from django.core.management import call_command
    from django.test import Client

    from apps.campaigns.models import Campaign
    from apps.companies.models import Company, Plan
    from apps.crm.models import Contact

    out = tmp_path / "seed.json"
    args = ["--agents", "3", "--contacts", "20", "--out", str(out), "--i-know-this-is-not-live"]
    call_command("loadtest_seed", *args)
    seed = json.loads(out.read_text(encoding="utf-8"))
    company = Company.objects.get(slug="load-test-ltd")
    assert len(seed["agents"]) == 3
    assert Contact.objects.filter(company=company).count() == 20
    assert (
        Campaign.objects.get(company=company)
        .channel_account.credential("api_url")
        .startswith("http://127.0.0.1:8790")
    )
    assert not Plan.objects.get(code="loadtest").is_active  # never offered to companies
    client = Client()
    client.cookies[seed["session_cookie"]] = seed["agents"][0]
    assert client.get("/app/inbox/").status_code == 200
    with pytest.raises(Exception, match="exists already"):
        call_command("loadtest_seed", *args)

    call_command("loadtest_seed", "--remove", "--out", str(out), "--i-know-this-is-not-live")
    assert not Company.objects.filter(slug="load-test-ltd").exists()
    assert not Plan.objects.filter(code="loadtest").exists()
    assert not out.exists()


def test_loadtest_seed_refuses_without_debug_and_the_flag():
    from django.core.management import CommandError, call_command

    with pytest.raises(CommandError, match="live server"):
        call_command("loadtest_seed", "--agents", "1")
