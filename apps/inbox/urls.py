"""/app/inbox/... (names in the "app" namespace)."""

from django.urls import path

from . import settings_views, views

urlpatterns = [
    path("inbox/", views.inbox, name="inbox"),
    path("inbox/list/", views.conversation_list, name="inbox_list"),
    path("inbox/counts/", views.counts, name="inbox_counts"),
    path("inbox/new/", views.start, name="inbox_start"),
    path("inbox/templates/", views.templates_for, name="inbox_templates"),
    path("inbox/files/<uuid:attachment_id>/", views.attachment, name="inbox_file"),
    path("inbox/email/<uuid:message_id>/", views.email_html, name="inbox_email_html"),
    path("inbox/<uuid:conversation_id>/", views.inbox, name="inbox_conversation"),
    path("inbox/<uuid:conversation_id>/messages/", views.thread_messages, name="inbox_messages"),
    path("inbox/<uuid:conversation_id>/header/", views.header, name="inbox_header"),
    path("inbox/<uuid:conversation_id>/side/", views.side_panel, name="inbox_side"),
    path("inbox/<uuid:conversation_id>/composer/", views.composer, name="inbox_composer"),
    path("inbox/<uuid:conversation_id>/send/", views.send, name="inbox_send"),
    path("inbox/<uuid:conversation_id>/note/", views.note, name="inbox_note"),
    path("inbox/<uuid:conversation_id>/retry/<uuid:message_id>/", views.retry, name="inbox_retry"),
    path("inbox/<uuid:conversation_id>/assign/", views.assign, name="inbox_assign"),
    path("inbox/<uuid:conversation_id>/team/", views.set_team, name="inbox_team"),
    path("inbox/<uuid:conversation_id>/status/", views.set_status, name="inbox_status"),
    path("inbox/<uuid:conversation_id>/priority/", views.set_priority, name="inbox_priority"),
    path("inbox/<uuid:conversation_id>/tags/", views.set_tags, name="inbox_tags"),
    path("inbox/<uuid:conversation_id>/unread/", views.mark_unread, name="inbox_unread"),
    # Settings (shown in the company settings menu)
    path("settings/inbox/", settings_views.inbox_settings, name="settings_inbox"),
    path("settings/canned/", settings_views.canned_list, name="settings_canned"),
    path("settings/canned/new/", settings_views.canned_create, name="settings_canned_create"),
    path("settings/canned/<uuid:canned_id>/", settings_views.canned_edit, name="settings_canned_edit"),
    path(
        "settings/canned/<uuid:canned_id>/delete/",
        settings_views.canned_delete,
        name="settings_canned_delete",
    ),
]
