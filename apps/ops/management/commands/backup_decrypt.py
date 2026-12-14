"""For a real restore: turn an encrypted backup back into a plain tar.

    python manage.py backup_decrypt backups/crm-20261214-014000.tar.enc restore.tar
    tar -xf restore.tar          -> database.dump, media/, private_media/, manifest.json
    pg_restore --no-owner --dbname <empty database> database.dump

docs/LAUNCH.md has the full steps.
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.ops import backups, streamcrypt


class Command(BaseCommand):
    help = "Decrypt a backup file into a plain tar archive."

    def add_arguments(self, parser):
        parser.add_argument("source")
        parser.add_argument("target")

    def handle(self, *args, **options):
        source, target = Path(options["source"]), Path(options["target"])
        if not source.exists():
            raise CommandError(f"{source} does not exist.")
        if target.exists():
            raise CommandError(f"{target} already exists; not overwriting it.")
        try:
            backups.decrypt_to(source, target)
        except (streamcrypt.DecryptError, streamcrypt.BackupKeyError) as exc:
            target.unlink(missing_ok=True)
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"{target}: {target.stat().st_size / 1024**2:.1f} MB"))
