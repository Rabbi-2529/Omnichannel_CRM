from django.urls import path

from . import feedback_views

# Included under /app/ (namespace "app").
urlpatterns = [
    path("report-a-problem/", feedback_views.report_problem, name="report_problem"),
    path("my-reports/", feedback_views.my_reports, name="my_reports"),
]
