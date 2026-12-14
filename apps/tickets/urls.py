"""/app/tickets/ and Settings -> Helpdesk (names in the "app" namespace)."""

from django.urls import path

from . import views

urlpatterns = [
    path("tickets/", views.ticket_list, name="tickets"),
    path("tickets/new/", views.ticket_create, name="ticket_create"),
    path(
        "tickets/from-conversation/<uuid:conversation_id>/",
        views.ticket_from_conversation,
        name="ticket_from_conversation",
    ),
    path("tickets/<uuid:ticket_id>/", views.ticket_detail, name="ticket_detail"),
    path("tickets/<uuid:ticket_id>/edit/", views.ticket_edit, name="ticket_edit"),
    path("tickets/<uuid:ticket_id>/update/", views.ticket_update, name="ticket_update"),
    path("tickets/<uuid:ticket_id>/timeline/", views.ticket_activity_add, name="ticket_activity_add"),
    path("tickets/<uuid:ticket_id>/delete/", views.ticket_delete, name="ticket_delete"),
    path("settings/helpdesk/", views.helpdesk_settings, name="settings_helpdesk"),
    path("settings/helpdesk/categories/new/", views.category_create, name="settings_category_create"),
    path("settings/helpdesk/categories/<uuid:category_id>/", views.category_edit, name="settings_category"),
    path(
        "settings/helpdesk/categories/<uuid:category_id>/delete/",
        views.category_delete,
        name="settings_category_delete",
    ),
    path("settings/helpdesk/sla/new/", views.sla_create, name="settings_sla_create"),
    path("settings/helpdesk/sla/<uuid:policy_id>/", views.sla_edit, name="settings_sla"),
    path("settings/helpdesk/sla/<uuid:policy_id>/delete/", views.sla_delete, name="settings_sla_delete"),
]
