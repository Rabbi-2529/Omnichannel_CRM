"""Forces a password change and two-factor setup before anything else, drops sessions that
skipped the two-factor step, and keeps root "log in as" sessions in check."""

from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django_otp import user_has_device

from apps.core.middleware import is_public, view_name

from . import impersonation

EXEMPT_VIEWS = {
    "accounts:logout",
    "accounts:login",
    "accounts:password_change",
    "accounts:two_factor_setup",
    "accounts:two_factor_verify",
    "accounts:set_language",
    "set_language",
    "health",
}

# Root may not change these for the user they are logged in as (plan section 3.4).
BLOCKED_WHILE_IMPERSONATING = {
    "accounts:password_change",
    "accounts:two_factor_setup",
    "accounts:two_factor_disable",
    "accounts:logout_other_devices",
}


class AccountGuardMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.impersonator = None
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not is_public(request):
            response = self._guard(request, user)
            if response is not None:
                return response
        return self.get_response(request)

    def _guard(self, request, user):
        name = view_name(request)
        root_id = impersonation.impersonator_id(request)
        if root_id is not None:
            return self._guard_impersonation(request, root_id, name)
        if name in EXEMPT_VIEWS:
            return None

        has_device = user_has_device(user)
        if has_device and not user.is_verified():
            # Two-factor was turned on in another session; this one never passed the code step.
            logout(request)
            messages.info(request, _("Please log in again with your two-factor code."))
            return redirect("accounts:login")

        if user.must_change_password:
            return redirect("accounts:password_change")

        if not has_device and user.requires_2fa():
            return redirect("accounts:two_factor_setup")
        return None

    def _guard_impersonation(self, request, root_id, name):
        root = impersonation.valid_impersonator(root_id)
        if root is None:  # the root user was deactivated or lost the permission meanwhile
            impersonation.end(request, root_id)
            logout(request)
            messages.info(request, _("The \u201clog in as\u201d session has ended. Please log in again."))
            return redirect("accounts:login")
        request.impersonator = root
        if name in BLOCKED_WHILE_IMPERSONATING:
            messages.error(request, _("Not possible while you are logged in as another user."))
            return redirect("app:dashboard")
        return None  # the user's own forced password change and two-factor steps do not apply to root
