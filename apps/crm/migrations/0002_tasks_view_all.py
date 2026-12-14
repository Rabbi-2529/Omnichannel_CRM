"""Give the new permission tasks.view_all to the Admin and Manager roles of existing companies
(new companies get it from DEFAULT_COMPANY_ROLES; Owner always has every code)."""

from django.db import migrations

CODE = "tasks.view_all"


def forwards(apps, schema_editor):
    Permission = apps.get_model("rbac", "Permission")
    Role = apps.get_model("rbac", "Role")
    permission, _created = Permission.objects.get_or_create(
        code=CODE,
        defaults={"label": "See and change everyone's tasks", "group": "Tasks", "level": "company", "sort_order": 0},
    )
    for role in Role.objects.filter(company__isnull=False, key__in=["owner", "admin", "manager"]):
        role.permissions.add(permission)


def backwards(apps, schema_editor):
    Permission = apps.get_model("rbac", "Permission")
    Permission.objects.filter(code=CODE).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("crm", "0001_initial"),
        ("rbac", "0001_initial"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
