"""/api/: the public REST API (v1), its OpenAPI schema and the docs page. Namespace "api", which the
company middleware leaves alone (API calls carry a key, not a login)."""

from django.urls import include, path
from rest_framework.routers import SimpleRouter

from . import docs, views

app_name = "api"

router = SimpleRouter(use_regex_path=False)
router.register("contacts", views.ContactViewSet, basename="contact")
router.register("channels", views.ChannelViewSet, basename="channel")
router.register("conversations", views.ConversationViewSet, basename="conversation")
router.register("messages", views.MessageViewSet, basename="message")
router.register("pipelines", views.PipelineViewSet, basename="pipeline")
router.register("deals", views.DealViewSet, basename="deal")
router.register("tickets", views.TicketViewSet, basename="ticket")

urlpatterns = [
    path("v1/", views.MeView.as_view(), name="me"),
    path("v1/", include(router.urls)),
    path("schema/", docs.schema, name="schema"),
    path("docs/", docs.docs_page, name="docs"),
    path("docs/<str:name>", docs.example_file, name="example"),
]
