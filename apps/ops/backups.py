"""Daily encrypted backups, kept BACKUP_KEEP_DAYS days and copied off this server, and the restore
drill that proves one can really be brought back.

A backup is one file, BACKUP_DIR/crm-YYYYmmdd-HHMMSS.tar.enc, encrypted with BACKUP_ENCRYPTION_KEY
(streamcrypt.py). Inside the tar:

    database.dump    pg_dump --format=custom
    media/...        logos, avatars (MEDIA_ROOT)
    private_media/... attachments, imports (PRIVATE_MEDIA_ROOT; temporary data exports left out)
    manifest.json    row count of every table and the number and size of the files

The row counts come from the same database snapshot pg_dump uses (pg_export_snapshot), so the
drill can expect them to match exactly even while people keep working.

The PostgreSQL tools run as BACKUP_PG_PREFIX + pg_dump / pg_restore: empty on a server with the
PostgreSQL 16 client installed; "docker exec -i -e PGPASSWORD <container>" to use the tools inside
the database container. BACKUP_PG_HOST / BACKUP_PG_PORT: the database's address as those tools see
it (default: the one in DATABASE_URL; inside the container: 127.0.0.1 and 5432).

Restore drill: decrypt, check every chunk, restore the dump into a new scratch database
(<name>_drill_<time>), compare every table's row count and the files with the manifest, then drop
the scratch database. The database user needs CREATEDB for that.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import shlex
import subprocess
import tarfile
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import psycopg
from django.conf import settings
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone

from apps.core.realtime import push_to_root

from . import streamcrypt
from .models import Backup, RestoreDrill

log = logging.getLogger(__name__)

TOOL_TIMEOUT = 6 * 60 * 60  # seconds a dump or restore may take
SKIP_PRIVATE = ("exports",)  # temporary company data exports are not backed up


class BackupError(Exception):
    pass


# --- Connections ---------------------------------------------------------------------------------
def _app_db() -> dict:
    """The database as this app reaches it (for counting, creating and dropping the scratch copy)."""
    db = settings.DATABASES["default"]
    return {
        "host": db.get("HOST") or "localhost",
        "port": str(db.get("PORT") or 5432),
        "user": db.get("USER") or "",
        "password": db.get("PASSWORD") or "",
        "dbname": db["NAME"],
    }


def _tool_db() -> dict:
    """The database as pg_dump / pg_restore reach it: inside the database's container it is
    127.0.0.1:5432 even when this app reaches it on another port (BACKUP_PG_HOST / _PORT)."""
    db = _app_db()
    db["host"] = getattr(settings, "BACKUP_PG_HOST", "") or db["host"]
    db["port"] = str(getattr(settings, "BACKUP_PG_PORT", "") or db["port"])
    return db


def _connect(dbname: str | None = None, **kwargs) -> psycopg.Connection:
    db = _app_db()
    return psycopg.connect(
        host=db["host"],
        port=db["port"],
        user=db["user"],
        password=db["password"],
        dbname=dbname or db["dbname"],
        connect_timeout=10,
        **kwargs,
    )


def _tool(name: str, *args: str, dbname: str | None = None) -> tuple[list[str], dict]:
    db = _tool_db()
    command = shlex.split(getattr(settings, "BACKUP_PG_PREFIX", "") or "") + [
        name,
        "--host",
        db["host"],
        "--port",
        db["port"],
        "--username",
        db["user"],
        "--no-password",
        "--dbname",
        dbname or db["dbname"],
        *args,
    ]
    env = {**os.environ, "PGPASSWORD": db["password"]}  # never on the command line
    return command, env


def _run(command: list[str], env: dict, *, stdin=None, stdout=None) -> None:
    try:
        done = subprocess.run(  # noqa: S603 - fixed tool names; values are passed as arguments
            command,
            env=env,
            stdin=stdin,
            stdout=stdout if stdout is not None else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=TOOL_TIMEOUT,
            check=False,
        )
    except FileNotFoundError as exc:
        raise BackupError(f"{command[0]} was not found; install the PostgreSQL 16 client tools") from exc
    except subprocess.TimeoutExpired as exc:
        raise BackupError(f"{command[0]} took longer than {TOOL_TIMEOUT // 3600} hours") from exc
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise BackupError(f"{Path(command[0]).name} failed: {message[-1] if message else done.returncode}")


def _tables(conn) -> list[str]:
    rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")
    return [r[0] for r in rows]


def _count(conn, table: str) -> int:
    return conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]  # noqa: S608 - names from pg_tables


# --- Making a backup -----------------------------------------------------------------------------
def _key() -> bytes:
    return streamcrypt.load_key(getattr(settings, "BACKUP_ENCRYPTION_KEY", ""))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _dump(target: Path) -> dict:
    """pg_dump into `target`; returns the row count of every table, read in the same snapshot."""
    with _connect(autocommit=False) as conn:
        conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        counts = {table: _count(conn, table) for table in _tables(conn)}
        command, env = _tool(
            "pg_dump", "--format=custom", "--no-owner", "--no-privileges", f"--snapshot={snapshot}"
        )
        with open(target, "wb") as out:
            _run(command, env, stdout=out)  # while the snapshot's transaction is still open
        conn.rollback()
    return counts


def _add_folder(tar: tarfile.TarFile, folder: Path, arcname: str, skip: tuple = ()) -> dict:
    found = {"count": 0, "bytes": 0}
    if not folder.exists():
        return found

    def keep(info: tarfile.TarInfo):
        relative = info.name[len(arcname) + 1 :]
        if relative.split("/", 1)[0] in skip:
            return None
        if info.isfile():
            found["count"] += 1
            found["bytes"] += info.size
        return info

    tar.add(str(folder), arcname=arcname, filter=keep)
    return found


def _migrations() -> dict:
    latest = {}
    for app, name in MigrationRecorder(connection).migration_qs.order_by("id").values_list("app", "name"):
        latest[app] = name
    return latest


def run_backup(*, trigger: str = "schedule", by=None) -> Backup:
    backup = Backup.objects.create(trigger=trigger, started_by=by)
    started = time.monotonic()
    folder = Path(settings.BACKUP_DIR)
    partial = None
    try:
        key = _key()
        folder.mkdir(parents=True, exist_ok=True)
        name = f"crm-{timezone.now():%Y%m%d-%H%M%S}.tar.enc"
        final = folder / name
        partial = folder / f"{name}.part"
        with tempfile.TemporaryDirectory() as work:
            dump = Path(work) / "database.dump"
            counts = _dump(dump)
            with open(partial, "wb") as raw:
                writer = streamcrypt.EncryptingWriter(raw, key)
                with tarfile.open(fileobj=writer, mode="w|") as tar:
                    tar.add(str(dump), arcname="database.dump")
                    media = _add_folder(tar, Path(settings.MEDIA_ROOT), "media")
                    private = _add_folder(
                        tar, Path(settings.PRIVATE_MEDIA_ROOT), "private_media", SKIP_PRIVATE
                    )
                    manifest = {
                        "format": 1,
                        "created_at": timezone.now().isoformat(),
                        "database": {
                            "name": _app_db()["dbname"],
                            "tables": counts,
                            "dump_bytes": dump.stat().st_size,
                        },
                        "migrations": _migrations(),
                        "files": {"media": media, "private_media": private},
                    }
                    data = json.dumps(manifest, indent=2).encode()
                    info = tarfile.TarInfo("manifest.json")
                    info.size = len(data)
                    info.mtime = int(time.time())
                    tar.addfile(info, io.BytesIO(data))
                writer.close()
        os.replace(partial, final)
        backup.file_name = name
        backup.size = final.stat().st_size
        backup.sha256 = _sha256(final)
        backup.manifest = manifest
        backup.status = Backup.Status.OK
    except Exception as exc:
        log.exception("backup failed")
        backup.status = Backup.Status.FAILED
        backup.error = str(exc)[:500]
        if partial is not None and partial.exists():
            partial.unlink()
    backup.finished_at = timezone.now()
    backup.duration_ms = int((time.monotonic() - started) * 1000)
    backup.save()
    if backup.status == Backup.Status.OK:
        _upload(backup)
        prune()
    push_to_root("root.system.changed", {"what": "backup"})
    return backup


def _upload(backup: Backup) -> None:
    """Copies the file off this server with BACKUP_UPLOAD_COMMAND ({path} = the file)."""
    template = getattr(settings, "BACKUP_UPLOAD_COMMAND", "")
    if not template:
        return
    path = str(Path(settings.BACKUP_DIR) / backup.file_name)
    command = [part.replace("{path}", path) for part in shlex.split(template)]
    try:
        _run(command, dict(os.environ))
    except BackupError as exc:
        backup.upload_error = str(exc)[:300]
    else:
        backup.uploaded, backup.upload_error = True, ""
    backup.save(update_fields=["uploaded", "upload_error", "updated_at"])


def prune(now=None) -> int:
    """Removes backups older than BACKUP_KEEP_DAYS from this server (and runs
    BACKUP_PRUNE_COMMAND for the off-site copies)."""
    now = now or timezone.now()
    cutoff = now - timedelta(days=settings.BACKUP_KEEP_DAYS)
    removed = 0
    for backup in Backup.objects.filter(status=Backup.Status.OK, created_at__lt=cutoff):
        path = Path(settings.BACKUP_DIR) / backup.file_name
        if backup.file_name and path.exists():
            path.unlink()
        backup.status = Backup.Status.REMOVED
        backup.save(update_fields=["status", "updated_at"])
        removed += 1
    template = getattr(settings, "BACKUP_PRUNE_COMMAND", "")
    if template:
        try:
            _run(shlex.split(template), dict(os.environ))
        except BackupError:
            log.warning("off-site prune failed", exc_info=True)
    return removed


# --- Restore drill -------------------------------------------------------------------------------
def _read_backup(path: Path, work: Path, key: bytes) -> tuple[dict, dict]:
    """Decrypts and reads the whole file (so every chunk is checked), keeps the dump, counts files."""
    seen = {"media": {"count": 0, "bytes": 0}, "private_media": {"count": 0, "bytes": 0}}
    manifest = None
    with open(path, "rb") as raw:
        reader = streamcrypt.DecryptingReader(raw, key)
        with tarfile.open(fileobj=reader, mode="r|") as tar:
            for member in tar:
                top = member.name.split("/", 1)[0]
                if member.name == "database.dump":
                    source = tar.extractfile(member)
                    with open(work / "database.dump", "wb") as out:
                        while block := source.read(1024 * 1024):
                            out.write(block)
                elif member.name == "manifest.json":
                    manifest = json.loads(tar.extractfile(member).read())
                elif top in seen and member.isfile():
                    seen[top]["count"] += 1
                    seen[top]["bytes"] += member.size
        # A tar stream ends with zero bytes up to a full record, and tarfile stops at the end
        # marker, so part of that padding can still be unread (how much depends on where the
        # encrypted chunks split the archive). Read it all, so the last chunk is checked too (a
        # cut-off file fails here), and refuse anything that is not padding.
        while rest := reader.read(1024 * 1024):
            if rest.strip(b"\0"):
                raise BackupError("the backup has data after the archive")
    if manifest is None or not (work / "database.dump").exists():
        raise BackupError("the backup has no manifest or no database dump")
    return manifest, seen


def run_drill(*, backup: Backup | None = None, trigger: str = "schedule", by=None) -> RestoreDrill:
    backup = backup or Backup.objects.filter(status=Backup.Status.OK).first()
    drill = RestoreDrill.objects.create(backup=backup, trigger=trigger, started_by=by)
    started = time.monotonic()
    details: dict = {}
    scratch = f"{_app_db()['dbname'][:35]}_drill_{timezone.now():%Y%m%d%H%M%S}"
    created = False
    try:
        if backup is None:
            raise BackupError("there is no backup to restore")
        path = Path(settings.BACKUP_DIR) / backup.file_name
        if not path.exists():
            raise BackupError(f"{backup.file_name} is not on this server")
        if _sha256(path) != backup.sha256:
            raise BackupError("the backup file changed since it was made (checksum differs)")
        details["backup"] = backup.file_name
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            manifest, files = _read_backup(path, work, _key())
            details["decrypted"] = True
            with _connect("postgres", autocommit=True) as admin:
                admin.execute(f'CREATE DATABASE "{scratch}"')
            created = True
            command, env = _tool(
                "pg_restore", "--no-owner", "--no-privileges", "--exit-on-error", dbname=scratch
            )
            with open(work / "database.dump", "rb") as dump:
                _run(command, env, stdin=dump)
        expected = manifest["database"]["tables"]
        mismatches = []
        with _connect(scratch, autocommit=True) as conn:
            restored = set(_tables(conn))
            for table, rows in expected.items():
                if table not in restored:
                    mismatches.append(f"{table}: missing")
                    continue
                got = _count(conn, table)
                if got != rows:
                    mismatches.append(f"{table}: {got} rows, expected {rows}")
        for top, wanted in manifest["files"].items():
            if files.get(top) != wanted:
                mismatches.append(f"{top}: {files.get(top)} files, expected {wanted}")
        details.update(
            tables=len(expected),
            rows=sum(expected.values()),
            files=sum(v["count"] for v in files.values()),
            file_bytes=sum(v["bytes"] for v in files.values()),
            mismatches=mismatches[:50],
            backup_made=manifest.get("created_at", ""),
        )
        drill.status = RestoreDrill.Status.FAILED if mismatches else RestoreDrill.Status.PASSED
        if mismatches:
            drill.error = f"{len(mismatches)} differences, first: {mismatches[0]}"[:500]
    except Exception as exc:
        log.exception("restore drill failed")
        drill.status = RestoreDrill.Status.FAILED
        drill.error = str(exc)[:500]
    finally:
        if created:
            try:
                with _connect("postgres", autocommit=True) as admin:
                    admin.execute(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)')
            except psycopg.Error:
                log.warning("could not drop the drill database %s", scratch, exc_info=True)
                details["left_behind"] = scratch
    drill.details = details
    drill.finished_at = timezone.now()
    drill.duration_ms = int((time.monotonic() - started) * 1000)
    drill.save()
    push_to_root("root.system.changed", {"what": "drill"})
    return drill


def decrypt_to(path: Path, out: Path) -> None:
    """For a real restore by hand: writes the plain tar of an encrypted backup."""
    with open(path, "rb") as raw, open(out, "wb") as target:
        reader = streamcrypt.DecryptingReader(raw, _key())
        while block := reader.read(1024 * 1024):
            target.write(block)
