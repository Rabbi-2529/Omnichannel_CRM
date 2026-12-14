"""/app/contacts/, /app/accounts/, /app/tasks/ and the Tags / Custom fields settings
(names in the "app" namespace)."""

from django.urls import path

from . import other_views as other
from . import views

urlpatterns = [
    path("contacts/", views.contact_list, name="contacts"),
    path("contacts/lookup/", views.contact_lookup, name="contact_lookup"),
    path("contacts/new/", views.contact_create, name="contact_create"),
    path("contacts/bulk/", views.contact_bulk, name="contacts_bulk"),
    path("contacts/export/", views.contact_export, name="contacts_export"),
    path("contacts/duplicates/", views.contact_duplicates, name="contacts_duplicates"),
    path("contacts/merge/", views.contact_merge, name="contacts_merge"),
    path("contacts/views/save/", views.segment_save, name="segment_save"),
    path("contacts/views/<uuid:segment_id>/delete/", views.segment_delete, name="segment_delete"),
    path("contacts/import/", other.import_list, name="contact_imports"),
    path("contacts/import/<uuid:import_id>/", other.import_detail, name="contact_import"),
    path("contacts/import/<uuid:import_id>/errors/", other.import_errors, name="contact_import_errors"),
    path("contacts/import/<uuid:import_id>/cancel/", other.import_cancel, name="contact_import_cancel"),
    path("contacts/<uuid:contact_id>/", views.contact_detail, name="contact_detail"),
    path("contacts/<uuid:contact_id>/edit/", views.contact_edit, name="contact_edit"),
    path("contacts/<uuid:contact_id>/delete/", views.contact_delete, name="contact_delete"),
    path("contacts/<uuid:contact_id>/identities/", views.identity_add, name="contact_identity_add"),
    path("contacts/<uuid:contact_id>/timeline/", views.activity_add, name="contact_activity_add"),
    path("identities/<uuid:identity_id>/delete/", views.identity_delete, name="identity_delete"),
    path("timeline/<uuid:activity_id>/delete/", views.activity_delete, name="activity_delete"),
    path("accounts/", other.account_list, name="accounts"),
    path("accounts/lookup/", other.account_lookup, name="account_lookup"),
    path("accounts/new/", other.account_create, name="account_create"),
    path("accounts/<uuid:account_id>/", other.account_detail, name="account_detail"),
    path("accounts/<uuid:account_id>/edit/", other.account_edit, name="account_edit"),
    path("accounts/<uuid:account_id>/delete/", other.account_delete, name="account_delete"),
    path("accounts/<uuid:account_id>/timeline/", other.account_activity_add, name="account_activity_add"),
    path("tasks/", other.task_list, name="tasks"),
    path("tasks/new/", other.task_create, name="task_create"),
    path("tasks/<uuid:task_id>/", other.task_detail, name="task_detail"),
    path("tasks/<uuid:task_id>/done/", other.task_toggle, name="task_toggle"),
    path("tasks/<uuid:task_id>/delete/", other.task_delete, name="task_delete"),
    path("settings/tags/", other.tag_list, name="settings_tags"),
    path("settings/tags/new/", other.tag_save, name="settings_tag_create"),
    path("settings/tags/<uuid:tag_id>/", other.tag_save, name="settings_tag_edit"),
    path("settings/tags/<uuid:tag_id>/delete/", other.tag_delete, name="settings_tag_delete"),
    path("settings/fields/", other.field_list, name="settings_fields"),
    path("settings/fields/new/", other.field_save, name="settings_field_create"),
    path("settings/fields/<uuid:field_id>/", other.field_save, name="settings_field_edit"),
    path("settings/fields/<uuid:field_id>/delete/", other.field_delete, name="settings_field_delete"),
]
