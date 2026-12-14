from django.apps import AppConfig
from django.db.models.signals import post_migrate


def _sync_after_migrate(sender, **kwargs):
    from .services import sync_permissions

    sync_permissions()


class RbacConfig(AppConfig):
    name = "apps.rbac"
    label = "rbac"
    verbose_name = "Roles and permissions"

    def ready(self):
        post_migrate.connect(_sync_after_migrate, sender=self, dispatch_uid="rbac_sync_permissions")
