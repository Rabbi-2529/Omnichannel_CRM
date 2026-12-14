"""/app/deals/ and Settings -> Pipelines / Products (names in the "app" namespace)."""

from django.urls import path

from . import views

urlpatterns = [
    path("deals/", views.deal_board, name="deals"),
    path("deals/board/", views.deal_board_part, name="deal_board_part"),
    path("deals/list/", views.deal_list, name="deal_list"),
    path("deals/new/", views.deal_create, name="deal_create"),
    path(
        "deals/from-conversation/<uuid:conversation_id>/",
        views.deal_from_conversation,
        name="deal_from_conversation",
    ),
    path("deals/<uuid:deal_id>/", views.deal_detail, name="deal_detail"),
    path("deals/<uuid:deal_id>/edit/", views.deal_edit, name="deal_edit"),
    path("deals/<uuid:deal_id>/move/", views.deal_move, name="deal_move"),
    path("deals/<uuid:deal_id>/close/", views.deal_close, name="deal_close"),
    path("deals/<uuid:deal_id>/delete/", views.deal_delete, name="deal_delete"),
    path("deals/<uuid:deal_id>/timeline/", views.deal_activity_add, name="deal_activity_add"),
    path("deals/<uuid:deal_id>/items/", views.deal_item_add, name="deal_item_add"),
    path("deal-items/<uuid:item_id>/delete/", views.deal_item_delete, name="deal_item_delete"),
    path("settings/pipelines/", views.pipeline_list, name="settings_pipelines"),
    path("settings/pipelines/new/", views.pipeline_create, name="settings_pipeline_create"),
    path("settings/pipelines/<uuid:pipeline_id>/", views.pipeline_edit, name="settings_pipeline"),
    path(
        "settings/pipelines/<uuid:pipeline_id>/delete/",
        views.pipeline_delete,
        name="settings_pipeline_delete",
    ),
    path("settings/pipelines/<uuid:pipeline_id>/stages/", views.stage_add, name="settings_stage_add"),
    path("settings/stages/<uuid:stage_id>/", views.stage_edit, name="settings_stage_edit"),
    path("settings/stages/<uuid:stage_id>/move/", views.stage_move, name="settings_stage_move"),
    path("settings/stages/<uuid:stage_id>/delete/", views.stage_delete, name="settings_stage_delete"),
    path("settings/products/", views.product_list, name="settings_products"),
    path("settings/products/new/", views.product_create, name="settings_product_create"),
    path("settings/products/<uuid:product_id>/", views.product_edit, name="settings_product"),
    path("settings/products/<uuid:product_id>/delete/", views.product_delete, name="settings_product_delete"),
]
