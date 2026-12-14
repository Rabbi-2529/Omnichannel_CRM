from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from apps.channels.urls import webhook_urlpatterns, widget_urlpatterns
from apps.core import views as core_views

urlpatterns = [
    path("", core_views.home, name="home"),
    path("health/", core_views.health, name="health"),
    path("", include("apps.accounts.urls")),
    path("root/", include("apps.root.urls")),
    path("app/", include("apps.companies.urls")),
    path("notifications/", include("apps.notifications.urls")),
    path("help/", include("apps.help.urls")),
    path("i18n/", include("django.conf.urls.i18n")),
    path("webhooks/", include(webhook_urlpatterns)),
    path("widget/", include(widget_urlpatterns)),
    path("api/", include("apps.api.urls")),
    path("", include("apps.core.public_urls")),
]

if settings.ENABLE_DJANGO_ADMIN:
    # Developer tool only. Root and companies use their own panels.
    urlpatterns.append(path("django-admin/", admin.site.urls))

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
