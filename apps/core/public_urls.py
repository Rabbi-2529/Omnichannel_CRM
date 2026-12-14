"""Pages outside any login ("public" namespace): rating our help, unsubscribing, CSP reports."""

from django.urls import path

from apps.campaigns.views import unsubscribe
from apps.core import csp
from apps.tickets.views import csat

app_name = "public"

urlpatterns = [
    path("r/<str:token>/", csat, name="csat"),
    path("u/<str:code>/", unsubscribe, name="unsubscribe"),
    path("csp-report/", csp.report, name="csp_report"),
]
