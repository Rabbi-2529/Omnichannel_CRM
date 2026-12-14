"""/app/settings/... (names live in the "app" namespace: app:settings_users, ...)."""

from django.urls import path

from . import roles, users, views

urlpatterns = [
    path("", views.settings_home, name="settings"),
    path("company/", views.company_profile, name="settings_company"),
    path("company/transfer/", views.transfer_ownership, name="settings_transfer"),
    path("hours/", views.business_hours, name="settings_hours"),
    path("users/", users.user_list, name="settings_users"),
    path("users/add/", users.user_add, name="settings_user_add"),
    path("users/<uuid:user_id>/", users.user_edit, name="settings_user_edit"),
    path("users/<uuid:user_id>/status/", users.user_status, name="settings_user_status"),
    path("users/<uuid:user_id>/access/", users.user_access, name="settings_user_access"),
    path("roles/", roles.role_list, name="settings_roles"),
    path("roles/new/", roles.role_create, name="settings_role_create"),
    path("roles/<uuid:role_id>/", roles.role_edit, name="settings_role_edit"),
    path("roles/<uuid:role_id>/delete/", roles.role_delete, name="settings_role_delete"),
    path("teams/", roles.team_list, name="settings_teams"),
    path("teams/new/", roles.team_create, name="settings_team_create"),
    path("teams/<uuid:team_id>/", roles.team_edit, name="settings_team_edit"),
    path("teams/<uuid:team_id>/delete/", roles.team_delete, name="settings_team_delete"),
]
