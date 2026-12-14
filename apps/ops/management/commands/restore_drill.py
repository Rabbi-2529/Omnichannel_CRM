"""Prove the last backup (or a named one) can be restored: decrypt it, restore the database into a
scratch database, compare every table's row count and the files with its manifest, drop the scratch
database. Nothing of the live data is touched.

    python manage.py restore_drill
    python manage.py restore_drill --file crm-20261214-014000.tar.enc
"""

from django.core.management.base import BaseCommand, CommandError

from apps.ops import backups
from apps.ops.models import Backup, RestoreDrill


class Command(BaseCommand):
    help = "Restore a backup into a scratch database and check it matches."

    def add_arguments(self, parser):
        parser.add_argument("--file", help="The backup's file name (default: the newest good backup).")

    def handle(self, *args, **options):
        backup = None
        if options["file"]:
            backup = Backup.objects.filter(file_name=options["file"]).first()
            if backup is None:
                raise CommandError(f"No backup named {options['file']}.")
        drill = backups.run_drill(backup=backup, trigger="command")
        d = drill.details
        if drill.status != RestoreDrill.Status.PASSED:
            for line in d.get("mismatches", []):
                self.stderr.write(f"  {line}")
            raise CommandError(f"Restore drill failed: {drill.error}")
        self.stdout.write(
            self.style.SUCCESS(
                f"Passed: {d['backup']} restored, {d['tables']} tables and {d['rows']} rows match, "
                f"{d['files']} files present, {drill.duration_ms / 1000:.1f} s"
            )
        )
