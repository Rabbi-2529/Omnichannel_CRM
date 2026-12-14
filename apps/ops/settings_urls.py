from django.urls import path

from . import views

# Included under /app/settings/ (namespace "app").
urlpatterns = [
    path("data/", views.company_data, name="settings_data"),
    path("data/<uuid:export_id>/download/", views.company_data_download, name="settings_data_download"),
]
