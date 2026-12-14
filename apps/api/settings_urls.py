from django.urls import path

from . import settings_views as views

# Included under /app/settings/ (namespace "app").
urlpatterns = [
    path("api/", views.api_keys, name="settings_api"),
    path("api/keys/<uuid:key_id>/revoke/", views.api_key_revoke, name="settings_api_revoke"),
    path("webhooks/", views.webhook_list, name="settings_webhooks"),
    path("webhooks/new/", views.webhook_create, name="settings_webhook_create"),
    path("webhooks/<uuid:endpoint_id>/", views.webhook_detail, name="settings_webhook"),
    path("webhooks/<uuid:endpoint_id>/edit/", views.webhook_edit, name="settings_webhook_edit"),
    path("webhooks/<uuid:endpoint_id>/secret/", views.webhook_secret, name="settings_webhook_secret"),
    path("webhooks/<uuid:endpoint_id>/toggle/", views.webhook_toggle, name="settings_webhook_toggle"),
    path("webhooks/<uuid:endpoint_id>/test/", views.webhook_test, name="settings_webhook_test"),
    path("webhooks/<uuid:endpoint_id>/delete/", views.webhook_delete, name="settings_webhook_delete"),
    path("webhooks/deliveries/<uuid:delivery_id>/", views.delivery_detail, name="settings_webhook_delivery"),
    path(
        "webhooks/deliveries/<uuid:delivery_id>/resend/",
        views.delivery_resend,
        name="settings_webhook_resend",
    ),
]
