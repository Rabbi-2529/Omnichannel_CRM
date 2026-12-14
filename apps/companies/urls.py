from django.urls import include, path

from apps.channels.urls import settings_urlpatterns as channel_settings_urls

from . import views

app_name = "app"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("realtime-test/", views.realtime_test, name="realtime_test"),
    path("appearance/", views.company_appearance, name="company_appearance"),
    path("subscription-expired/", views.subscription_expired, name="subscription_expired"),
    path("settings/billing/", include("apps.billing.urls")),
    path("settings/", include("apps.api.settings_urls")),
    path("settings/", include("apps.ops.settings_urls")),
    path("", include("apps.ops.app_urls")),
    path("settings/", include("apps.company_admin.urls")),
    path("", include("apps.crm.urls")),
    path("", include("apps.inbox.urls")),
    path("", include(channel_settings_urls)),
    path("", include("apps.sales.urls")),
    path("", include("apps.tickets.urls")),
    path("", include("apps.campaigns.urls")),
    path("", include("apps.automation.urls")),
    path("", include("apps.reports.urls")),
]
