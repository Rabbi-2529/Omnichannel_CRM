from django.urls import path

from . import views

app_name = "notifications"

urlpatterns = [
    path("dropdown/", views.dropdown, name="dropdown"),
    path("read-all/", views.read_all, name="read_all"),
    path("<uuid:public_id>/open/", views.open_notification, name="open"),
]
