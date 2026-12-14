from django.urls import path

from apps.ops import feedback_views as feedback
from apps.ops import views as ops

from . import billing, companies, plans, reports, staff, system, views

app_name = "root"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    # Companies
    path("companies/", companies.company_list, name="companies"),
    path("companies/create/", companies.company_create, name="company_create"),
    path("companies/<uuid:company_id>/", companies.company_detail, name="company_detail"),
    path("companies/<uuid:company_id>/edit/", companies.company_edit, name="company_edit"),
    path("companies/<uuid:company_id>/plan/", companies.company_plan, name="company_plan"),
    path(
        "companies/<uuid:company_id>/subscription/",
        companies.company_subscription,
        name="company_subscription",
    ),
    path("companies/<uuid:company_id>/status/", companies.company_status, name="company_status"),
    path("companies/<uuid:company_id>/invoice/", billing.company_invoice, name="company_invoice"),
    path("companies/<uuid:company_id>/export/", ops.root_company_export, name="company_export"),
    path(
        "companies/<uuid:company_id>/export/<uuid:export_id>/download/",
        ops.root_company_export_download,
        name="company_export_download",
    ),
    # Billing (Phase 10)
    path("billing/", billing.billing, name="billing"),
    path("billing/invoices/<uuid:invoice_id>/", billing.billing_invoice, name="billing_invoice"),
    path("billing/invoices/<uuid:invoice_id>/pdf/", billing.billing_invoice_pdf, name="billing_invoice_pdf"),
    path(
        "companies/<uuid:company_id>/users/<uuid:user_id>/access/",
        companies.company_user_access,
        name="company_user_access",
    ),
    path(
        "companies/<uuid:company_id>/users/<uuid:user_id>/login-as/",
        companies.company_login_as,
        name="company_login_as",
    ),
    # Plans
    path("plans/", plans.plan_list, name="plans"),
    path("plans/create/", plans.plan_create, name="plan_create"),
    path("plans/<slug:code>/edit/", plans.plan_edit, name="plan_edit"),
    path("plans/<slug:code>/toggle/", plans.plan_toggle, name="plan_toggle"),
    # Root staff and roles
    path("staff/", staff.staff_list, name="staff"),
    path("staff/add/", staff.staff_add, name="staff_add"),
    path("staff/<uuid:user_id>/edit/", staff.staff_edit, name="staff_edit"),
    path("staff/<uuid:user_id>/status/", staff.staff_status, name="staff_status"),
    path("staff/<uuid:user_id>/access/", staff.staff_access, name="staff_access"),
    path("staff/roles/", staff.role_list, name="roles"),
    path("staff/roles/create/", staff.role_create, name="role_create"),
    path("staff/roles/<uuid:role_id>/edit/", staff.role_edit, name="role_edit"),
    path("staff/roles/<uuid:role_id>/delete/", staff.role_delete, name="role_delete"),
    # Settings and audit log
    path("settings/", system.settings_view, name="settings"),
    path("settings/test-email/", system.settings_test_email, name="settings_test_email"),
    path("audit-log/", system.audit_log, name="audit_log"),
    path("system/", ops.system, name="system"),
    path("fix-list/", feedback.feedback_list, name="feedback"),
    path("fix-list/<uuid:report_id>/", feedback.feedback_detail, name="feedback_detail"),
    path("pilot/", feedback.pilot, name="pilot"),
    path("pilot/add/", feedback.pilot_add, name="pilot_add"),
    path("pilot/<uuid:company_id>/<slug:action>/", feedback.pilot_change, name="pilot_change"),
    path("system/run/<slug:what>/", ops.system_run, name="system_run"),
    # Platform reports (Phase 9)
    path("reports/", reports.reports, name="reports"),
]
