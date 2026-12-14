"""Sets request.company, blocks users of suspended / closed companies, and applies timezone and language."""

import zoneinfo

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import Resolver404, resolve
from django.utils import timezone, translation

# Pages a user of a company whose subscription expired may still open (owner / billing users only):
# their profile and the billing pages, so they can pay and the company comes back by itself, and
# Settings → Your data, so they can always take their data.
EXPIRED_ALLOWED_VIEWS = {
    "app:settings_billing",
    "app:billing_quote",
    "app:billing_invoice_create",
    "app:billing_invoice",
    "app:billing_invoice_pdf",
    "app:billing_pay",
    "app:billing_confirm",
    "app:billing_invoice_cancel",
    "notifications:dropdown",
    "notifications:open",
    "notifications:read_all",
    "accounts:logout",
    "accounts:stop_impersonation",
    "accounts:profile",
    "accounts:password_change",
    "accounts:two_factor_setup",
    "accounts:two_factor_verify",
    "accounts:set_language",
    "app:subscription_expired",
    "app:settings_data",  # a company may always take its data with it
    "app:settings_data_download",
    "app:report_problem",  # a problem can always be reported
    "app:my_reports",
    "help:index",
    "help:guide",
    "set_language",
    "health",
}


# Pages for the outside world (website visitors, provider webhooks, customers rating us or
# unsubscribing, programs calling the public API with a key): whoever may be logged in in the same
# browser plays no part there.
PUBLIC_NAMESPACES = {"widget", "webhooks", "public", "api"}


def is_public(request) -> bool:
    return view_name(request).split(":", 1)[0] in PUBLIC_NAMESPACES


def view_name(request) -> str:
    try:
        return resolve(request.path_info).view_name
    except Resolver404:
        return ""


class CurrentCompanyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.company = None
        timezone.deactivate()
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not is_public(request):
            response = self._check_company(request, user)
            if response is not None:
                return response
            self._activate_locale(request, user)
        return self.get_response(request)

    def _check_company(self, request, user):
        if not user.is_company_user:
            return None
        from apps.accounts.services import company_access_problem
        from apps.companies.models import Company

        problem = company_access_problem(user)
        if problem is not None:
            logout(request)
            messages.error(request, problem.message)
            return redirect(settings.LOGIN_URL)

        request.company = user.company
        if user.company.status == Company.Status.EXPIRED and view_name(request) not in EXPIRED_ALLOWED_VIEWS:
            return redirect("app:settings_billing")
        return None

    def _activate_locale(self, request, user):
        company = request.company
        tz_name = user.timezone or (company.timezone if company else "") or settings.TIME_ZONE
        try:
            timezone.activate(zoneinfo.ZoneInfo(tz_name))
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            timezone.activate(zoneinfo.ZoneInfo(settings.TIME_ZONE))

        language = user.language or (company.language if company else "")
        if language and language in dict(settings.LANGUAGES):
            translation.activate(language)
            request.LANGUAGE_CODE = language
