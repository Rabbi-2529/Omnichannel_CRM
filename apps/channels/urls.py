"""Public URLs of channels: provider webhooks and the website chat widget."""

from django.urls import path

from apps.billing.urls import webhook_urlpatterns as billing_webhooks

from . import settings_views, webhooks, widget_views

webhook_urlpatterns = (
    [
        path("meta/", webhooks.meta, name="meta"),
        path("meta/<uuid:company_id>/", webhooks.meta_company, name="meta_company"),
        path("telegram/<uuid:channel_id>/", webhooks.telegram, name="telegram"),
        *billing_webhooks,
    ],
    "webhooks",
)

widget_urlpatterns = (
    [
        path("<str:key>.js", widget_views.loader, name="loader"),
        path("f/<str:signed>/", widget_views.visitor_file, name="file"),
        path("<str:key>/", widget_views.frame, name="frame"),
        path("<str:key>/upload/", widget_views.upload, name="upload"),
    ],
    "widget",
)

# Company settings (included under /app/, names in the "app" namespace)
settings_urlpatterns = [
    path("settings/channels/", settings_views.channel_list, name="settings_channels"),
    path("settings/channels/add/", settings_views.channel_add, name="settings_channel_add"),
    path(
        "settings/channels/add/<str:channel_type>/",
        settings_views.channel_create,
        name="settings_channel_create",
    ),
    path("settings/channels/meta-app/", settings_views.meta_app_settings, name="settings_meta_app"),
    path(
        "settings/channels/facebook/", settings_views.facebook_start, name="settings_channel_facebook_start"
    ),
    path(
        "settings/channels/facebook/return/",
        settings_views.facebook_return,
        name="settings_channel_facebook_return",
    ),
    path("settings/channels/<uuid:channel_id>/", settings_views.channel_detail, name="settings_channel"),
    path(
        "settings/channels/<uuid:channel_id>/test/", settings_views.channel_test, name="settings_channel_test"
    ),
    path(
        "settings/channels/<uuid:channel_id>/toggle/",
        settings_views.channel_toggle,
        name="settings_channel_toggle",
    ),
    path(
        "settings/channels/<uuid:channel_id>/delete/",
        settings_views.channel_delete,
        name="settings_channel_delete",
    ),
    path(
        "settings/channels/<uuid:channel_id>/templates/sync/",
        settings_views.sync_templates,
        name="settings_channel_sync",
    ),
    path(
        "settings/channels/<uuid:channel_id>/balance/",
        settings_views.sms_balance,
        name="settings_channel_balance",
    ),
]
