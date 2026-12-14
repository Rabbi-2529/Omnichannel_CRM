"""/app/automation/ (names in the "app" namespace)."""

from django.urls import path

from . import views

urlpatterns = [
    path("automation/", views.rule_list, name="automation"),
    path("automation/new/", views.rule_create, name="automation_rule_create"),
    path("automation/log/", views.automation_log, name="automation_log"),
    path("automation/menu-bot/", views.menu_bot, name="automation_menu_bot"),
    path("automation/<uuid:rule_id>/", views.rule_edit, name="automation_rule"),
    path("automation/<uuid:rule_id>/toggle/", views.rule_toggle, name="automation_rule_toggle"),
    path("automation/<uuid:rule_id>/move/", views.rule_move, name="automation_rule_move"),
    path("automation/<uuid:rule_id>/delete/", views.rule_delete, name="automation_rule_delete"),
]
