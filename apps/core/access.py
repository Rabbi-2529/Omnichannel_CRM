"""Who may open a page: root panel pages, company panel pages.

Function views:  @root_required / @company_required
Class views:     RootRequiredMixin / CompanyRequiredMixin
Permission codes are checked with apps.rbac.decorators.require_perm on top of these.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils.translation import gettext as _


def _root_check(request):
    user = request.user
    if not user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if not user.is_root_user:
        raise PermissionDenied
    return None


def _company_check(request):
    user = request.user
    if not user.is_authenticated:
        return redirect_to_login(request.get_full_path())
    if user.is_root_user:
        messages.info(request, _("Root users work in the root panel."))
        return redirect("root:dashboard")
    if getattr(request, "company", None) is None:
        raise PermissionDenied
    return None


def root_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        return _root_check(request) or view(request, *args, **kwargs)

    return wrapper


def company_required(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        return _company_check(request) or view(request, *args, **kwargs)

    return wrapper


class RootRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        return _root_check(request) or super().dispatch(request, *args, **kwargs)


class CompanyRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        return _company_check(request) or super().dispatch(request, *args, **kwargs)


def feature_required(name: str):
    """The company's plan must include this feature (Plan.features). Put it under
    @company_required. Without it the page explains that the plan does not have it."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            company = getattr(request, "company", None)
            if company is not None and not company.has_feature(name):
                from django.shortcuts import render

                from apps.companies.models import FEATURES

                return render(
                    request, "feature_missing.html", {"feature": FEATURES.get(name, name)}, status=403
                )
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
