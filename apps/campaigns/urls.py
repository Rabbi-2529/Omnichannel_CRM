"""/app/campaigns/ (names in the "app" namespace)."""

from django.urls import path

from . import views

urlpatterns = [
    path("campaigns/", views.campaign_list, name="campaigns"),
    path("campaigns/new/", views.campaign_create, name="campaign_create"),
    path("campaigns/opt-outs/", views.optout_list, name="campaign_optouts"),
    path("campaigns/opt-outs/<uuid:optout_id>/delete/", views.optout_delete, name="campaign_optout_delete"),
    path("campaigns/<uuid:campaign_id>/", views.campaign_detail, name="campaign_detail"),
    path("campaigns/<uuid:campaign_id>/edit/", views.campaign_edit, name="campaign_edit"),
    path("campaigns/<uuid:campaign_id>/recipients/", views.campaign_recipients, name="campaign_recipients"),
    path("campaigns/<uuid:campaign_id>/launch/", views.campaign_launch, name="campaign_launch"),
    path("campaigns/<uuid:campaign_id>/action/", views.campaign_action, name="campaign_action"),
    path("campaigns/<uuid:campaign_id>/test/", views.campaign_test, name="campaign_test"),
    path("campaigns/<uuid:campaign_id>/copy/", views.campaign_copy, name="campaign_copy"),
    path("campaigns/<uuid:campaign_id>/delete/", views.campaign_delete, name="campaign_delete"),
    path("contacts/<uuid:contact_id>/opt-out/", views.contact_optout, name="contact_optout"),
]
