"""/app/settings/billing/... (names in the "app" namespace) and the payment webhooks."""

from django.urls import path

from . import views, webhooks

urlpatterns = [
    path("", views.billing_home, name="settings_billing"),
    path("quote/", views.billing_quote, name="billing_quote"),
    path("invoices/new/", views.billing_invoice_create, name="billing_invoice_create"),
    path("invoices/<uuid:invoice_id>/", views.billing_invoice, name="billing_invoice"),
    path("invoices/<uuid:invoice_id>/pdf/", views.billing_invoice_pdf, name="billing_invoice_pdf"),
    path("invoices/<uuid:invoice_id>/pay/", views.billing_pay, name="billing_pay"),
    path("invoices/<uuid:invoice_id>/confirm/", views.billing_confirm, name="billing_confirm"),
    path("invoices/<uuid:invoice_id>/cancel/", views.billing_invoice_cancel, name="billing_invoice_cancel"),
]

webhook_urlpatterns = [
    path("payments/bkash/", webhooks.bkash_callback, name="payment_bkash"),
    path("payments/sslcommerz/", webhooks.sslcommerz_ipn, name="payment_sslcommerz"),
    path("payments/sslcommerz/return/", webhooks.sslcommerz_return, name="payment_sslcommerz_return"),
]
