from django.apps import AppConfig


class ApiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.api"
    label = "api"
    verbose_name = "Public API and webhooks"

    def ready(self):
        from . import schema  # noqa: F401 - registers the API key with drf-spectacular
