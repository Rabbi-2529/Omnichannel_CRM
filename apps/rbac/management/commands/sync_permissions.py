from django.core.management.base import BaseCommand

from apps.rbac.services import sync_permissions


class Command(BaseCommand):
    help = "Make the permission table match apps/rbac/permissions.py (also runs after every migrate)."

    def handle(self, *args, **options):
        result = sync_permissions()
        self.stdout.write(
            self.style.SUCCESS(
                "Permissions: {created} created, {updated} updated, {removed} removed".format(**result)
            )
        )
