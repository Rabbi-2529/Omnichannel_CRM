"""Make an encrypted backup now (the same as the daily one).

python manage.py backup              back up, copy off-site, remove old ones
python manage.py backup --new-key    print a new BACKUP_ENCRYPTION_KEY (and do nothing else)
python manage.py backup --list       the backups this server knows
"""

from django.core.management.base import BaseCommand, CommandError

from apps.ops import backups, streamcrypt
from apps.ops.models import Backup


class Command(BaseCommand):
    help = "Make an encrypted backup of the database and the uploaded files."

    def add_arguments(self, parser):
        parser.add_argument("--new-key", action="store_true", help="Print a new encryption key.")
        parser.add_argument("--list", action="store_true", help="List the backups.")

    def handle(self, *args, **options):
        if options["new_key"]:
            self.stdout.write(streamcrypt.new_key())
            self.stderr.write("Put it in BACKUP_ENCRYPTION_KEY and keep a copy away from this server.")
            return
        if options["list"]:
            for b in Backup.objects.all()[:60]:
                self.stdout.write(
                    f"{b.created_at:%Y-%m-%d %H:%M}  {b.status:8}  {b.size / 1024**2:9.1f} MB  "
                    f"{'off-site' if b.uploaded else '        '}  {b.file_name or b.error[:60]}"
                )
            return
        backup = backups.run_backup(trigger="command")
        if backup.status != Backup.Status.OK:
            raise CommandError(f"Backup failed: {backup.error}")
        tables = backup.manifest["database"]["tables"]
        files = backup.manifest["files"]
        file_count = files["media"]["count"] + files["private_media"]["count"]
        self.stdout.write(
            self.style.SUCCESS(
                f"{backup.file_name}: {backup.size / 1024**2:.1f} MB, {len(tables)} tables, "
                f"{sum(tables.values())} rows, {file_count} files, "
                f"{backup.duration_ms / 1000:.1f} s"
            )
        )
        if backup.upload_error:
            self.stderr.write(f"Not copied off-site: {backup.upload_error}")
