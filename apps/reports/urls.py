from django.urls import path

from . import views

# Names live in the "app" namespace (included by apps/companies/urls.py). No URL takes an ID:
# filters are query values, checked against the company's own rows (apps/reports/forms.py).
urlpatterns = [
    path("reports/", views.overview, name="reports"),
    path("reports/conversations/", views.conversations, name="reports_conversations"),
    path("reports/agents/", views.agents, name="reports_agents"),
    path("reports/tickets/", views.helpdesk, name="reports_helpdesk"),
    path("reports/satisfaction/", views.csat, name="reports_csat"),
    path("reports/sales/", views.sales, name="reports_sales"),
    path("reports/campaigns/", views.campaigns, name="reports_campaigns"),
    path("reports/dashboard-card/", views.dashboard_card, name="reports_card"),
]
