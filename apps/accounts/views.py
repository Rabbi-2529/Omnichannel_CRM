"""Login, two-factor login, logout, password change / reset, invites, profile."""

import json
import time

import segno
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST
from django_otp import user_has_device
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.core import audit, theme
from apps.core.realtime import push_to_user
from apps.core.utils import get_client_ip, get_user_agent

from . import impersonation, services
from .forms import (
    ConfirmPasswordForm,
    LoginForm,
    NotificationPrefsForm,
    OTPForm,
    PasswordChangeForm,
    PasswordResetForm,
    ProfileForm,
    SetPasswordForm,
)
from .models import LoginLog, User

PRE_2FA_USER = "pre_2fa_user_id"
PRE_2FA_BACKEND = "pre_2fa_backend"
PRE_2FA_AT = "pre_2fa_at"
PRE_2FA_NEXT = "pre_2fa_next"
PRE_2FA_TRIES = "pre_2fa_tries"
PRE_2FA_SECONDS = 300
MAX_OTP_TRIES = 5


def _log(request, event, *, user=None, email="", reason=""):
    LoginLog.objects.create(
        user=user,
        email=(email or getattr(user, "email", ""))[:254],
        event=event,
        reason=reason[:100],
        ip_address=get_client_ip(request),
        user_agent=get_user_agent(request),
    )


def _safe_next(request, value):
    if value and url_has_allowed_host_and_scheme(value, {request.get_host()}, request.is_secure()):
        return value
    return None


def _clear_pre_2fa(request):
    for key in (PRE_2FA_USER, PRE_2FA_BACKEND, PRE_2FA_AT, PRE_2FA_NEXT, PRE_2FA_TRIES):
        request.session.pop(key, None)


# --- Login ----------------------------------------------------------------------------------------
@sensitive_post_parameters("password")
@csrf_protect
@never_cache
def login_view(request):
    if request.user.is_authenticated:
        return redirect(services.landing_url(request.user))

    next_url = _safe_next(request, request.POST.get("next") or request.GET.get("next"))
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        user = authenticate(request, email=email, password=form.cleaned_data["password"])
        if user is None:
            # A locked-out request never gets here: django-axes answers with the lockout page.
            form.add_error(None, _("The email or password is not correct."))
        else:
            problem = services.company_access_problem(user)
            if problem is not None:
                _log(request, LoginLog.Event.BLOCKED, user=user, reason=problem.code)
                form.add_error(None, problem.message)
            elif user_has_device(user):
                _clear_pre_2fa(request)
                request.session[PRE_2FA_USER] = user.pk
                request.session[PRE_2FA_BACKEND] = user.backend
                request.session[PRE_2FA_AT] = int(time.time())
                request.session[PRE_2FA_NEXT] = next_url or ""
                return redirect("accounts:two_factor_verify")
            else:
                auth_login(request, user)
                return redirect(next_url or services.landing_url(user))

    return render(request, "accounts/login.html", {"form": form, "next": next_url or ""})


@sensitive_post_parameters("token")
@csrf_protect
@never_cache
def two_factor_verify(request):
    """Second login step for users with an authenticator app."""
    user_id = request.session.get(PRE_2FA_USER)
    started = request.session.get(PRE_2FA_AT, 0)
    if not user_id or time.time() - started > PRE_2FA_SECONDS:
        _clear_pre_2fa(request)
        messages.info(request, _("Please log in again."))
        return redirect("accounts:login")

    user = get_user_model().objects.select_related("company").filter(pk=user_id).first()
    if user is None or not user.is_active:
        _clear_pre_2fa(request)
        return redirect("accounts:login")

    form = OTPForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        device = _match_totp(user, form.cleaned_data["token"])
        if device is not None:
            user.backend = request.session.get(PRE_2FA_BACKEND)
            next_url = request.session.get(PRE_2FA_NEXT) or None
            _clear_pre_2fa(request)
            user.otp_device = device  # django_otp marks this session as verified on login
            auth_login(request, user)
            return redirect(next_url or services.landing_url(user))

        tries = request.session.get(PRE_2FA_TRIES, 0) + 1
        request.session[PRE_2FA_TRIES] = tries
        _log(request, LoginLog.Event.OTP_FAILED, user=user)
        if tries >= MAX_OTP_TRIES:
            _clear_pre_2fa(request)
            messages.error(request, _("Too many wrong codes. Please log in again."))
            return redirect("accounts:login")
        form.add_error("token", _("The code is not correct or has expired."))

    return render(request, "accounts/two_factor_verify.html", {"form": form, "user_email": user.email})


def _match_totp(user, token):
    for device in TOTPDevice.objects.devices_for_user(user, confirmed=True):
        if device.verify_token(token):
            return device
    return None


@require_POST
def logout_view(request):
    if impersonation.is_impersonating(request):
        return stop_impersonation(request)  # "Log out" while logged in as someone = back to root
    auth_logout(request)
    messages.success(request, _("You have logged out."))
    return redirect("accounts:login")


@require_POST
def stop_impersonation(request):
    """The red bar's "Return to root" button."""
    if not impersonation.is_impersonating(request):
        return redirect("home")
    request._impersonation_login = True
    root, company_id = impersonation.stop(request)
    if root is None:
        messages.info(request, _("Please log in again."))
        return redirect("accounts:login")
    messages.success(request, _("You are back in the root panel."))
    if company_id:
        return redirect("root:company_detail", company_id=company_id)
    return redirect("root:dashboard")


# --- Two-factor setup -----------------------------------------------------------------------------
@login_required
@never_cache
def two_factor_setup(request):
    user = request.user
    if user_has_device(user):
        messages.info(request, _("Two-factor login is already on."))
        return redirect("accounts:profile")

    device = TOTPDevice.objects.filter(user=user, confirmed=False).first()
    if device is None:
        device = TOTPDevice.objects.create(user=user, name="Authenticator app", confirmed=False)

    form = OTPForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if device.verify_token(form.cleaned_data["token"]):
            device.confirmed = True
            device.save(update_fields=["confirmed"])
            from django_otp import login as otp_login

            otp_login(request, device)
            audit.log("user.2fa_enabled", request=request, obj=user)
            messages.success(request, _("Two-factor login is on. You will need a code each time you log in."))
            return redirect(services.landing_url(user))
        form.add_error("token", _("The code is not correct. Check the time on your phone and try again."))

    qr_svg = segno.make(device.config_url, error="m").svg_inline(scale=5, dark="#182433", light="#ffffff")
    secret = _base32_secret(device)
    return render(
        request,
        "accounts/two_factor_setup.html",
        {"form": form, "qr_svg": qr_svg, "secret": secret, "required": user.requires_2fa()},
    )


def _base32_secret(device) -> str:
    import base64

    raw = base64.b32encode(device.bin_key).decode().rstrip("=")
    return " ".join(raw[i : i + 4] for i in range(0, len(raw), 4))


@login_required
@require_POST
def two_factor_disable(request):
    user = request.user
    if user.requires_2fa():
        messages.error(request, _("Two-factor login is required for your account and cannot be turned off."))
        return redirect("accounts:profile")
    form = ConfirmPasswordForm(user, request.POST)
    if form.is_valid():
        TOTPDevice.objects.filter(user=user).delete()
        audit.log("user.2fa_disabled", request=request, obj=user)
        messages.success(request, _("Two-factor login is off."))
    else:
        messages.error(request, form.errors["password"][0])
    return redirect("accounts:profile")


# --- Passwords ------------------------------------------------------------------------------------
class PasswordChangeView(auth_views.PasswordChangeView):
    form_class = PasswordChangeForm
    template_name = "accounts/password_change.html"

    def get_success_url(self):
        return services.landing_url(self.request.user)

    def form_valid(self, form):
        response = super().form_valid(form)
        audit.log("user.password_changed", request=self.request, obj=self.request.user)
        messages.success(self.request, _("Your password has been changed."))
        return response


class PasswordResetView(auth_views.PasswordResetView):
    form_class = PasswordResetForm
    template_name = "accounts/password_reset.html"
    success_url = reverse_lazy("accounts:password_reset_done")


class PasswordResetDoneView(auth_views.PasswordResetDoneView):
    template_name = "accounts/password_reset_done.html"


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    form_class = SetPasswordForm
    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")

    def form_valid(self, form):
        response = super().form_valid(form)
        audit.log("user.password_reset", request=self.request, actor=form.user, obj=form.user)
        return response


class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "accounts/password_reset_complete.html"


# --- Invitations ----------------------------------------------------------------------------------
@sensitive_post_parameters("new_password1", "new_password2")
@csrf_protect
@never_cache
def invite_accept(request, token):
    if request.user.is_authenticated:
        auth_logout(request)
    invitation = services.get_usable_invitation(token)
    if invitation is None:
        return render(request, "accounts/invite_invalid.html", status=410)

    user = invitation.user
    form = SetPasswordForm(user, request.POST or None)
    for field in form.fields.values():
        field.widget.attrs.setdefault("class", "form-control")
    if request.method == "POST" and form.is_valid():
        services.accept_invitation(invitation, form.cleaned_data["new_password1"], request=request)
        user = get_user_model().objects.get(pk=user.pk)
        problem = services.company_access_problem(user)
        if problem is not None:
            messages.error(request, problem.message)
            return redirect("accounts:login")
        auth_login(request, user, backend="apps.accounts.backends.EmailBackend")
        messages.success(request, _("Welcome! Your password is set."))
        return redirect(services.landing_url(user))

    return render(request, "accounts/invite_accept.html", {"form": form, "invited_user": user})


# --- Profile --------------------------------------------------------------------------------------
@login_required
def profile(request):
    user = request.user
    form = ProfileForm(request.POST or None, request.FILES or None, instance=user)
    if request.method == "POST" and form.is_valid():
        form.save()
        audit.log("user.profile_updated", request=request, obj=user, changes={"fields": form.changed_data})
        messages.success(request, _("Your profile is saved."))
        return redirect("accounts:profile")
    return render(
        request,
        "accounts/profile.html",
        {
            "form": form,
            "has_2fa": user_has_device(user),
            "requires_2fa": user.requires_2fa(),
            "password_form": ConfirmPasswordForm(user),
            "recent_logins": user.login_logs.all()[:8],
            "prefs_form": NotificationPrefsForm(user=user),
        },
    )


@login_required
@require_POST
def notification_prefs(request):
    """My profile → Notifications. Every open tab of mine follows at once."""
    form = NotificationPrefsForm(request.POST, user=request.user)
    if form.is_valid():
        prefs = form.save()
        push_to_user(request.user.pk, "account.notification_prefs", prefs)
        messages.success(request, _("Your notification choices are saved."))
    return redirect(reverse("accounts:profile") + "#notifications")


@login_required
@require_POST
def logout_other_devices(request):
    services.log_out_other_devices(request, request.user)
    messages.success(request, _("All your other devices have been logged out."))
    return redirect("accounts:profile")


@login_required
@require_POST
def set_availability(request):
    value = request.POST.get("availability", "")
    if value not in User.Availability.values:
        return HttpResponse(status=400)
    services.set_availability(request.user, value)
    if request.headers.get("HX-Request"):
        return HttpResponse(status=204)
    return redirect(request.META.get("HTTP_REFERER") or services.landing_url(request.user))


@require_POST
def set_language(request):
    """Save the language on the user (logged in) and in a cookie (everyone)."""
    language = request.POST.get("language", "")
    if language not in dict(settings.LANGUAGES):
        return redirect("home")
    if request.user.is_authenticated:
        request.user.language = language
        request.user.save(update_fields=["language", "updated_at"])
    next_url = _safe_next(request, request.POST.get("next")) or reverse("home")
    response = redirect(next_url)
    response.set_cookie(settings.LANGUAGE_COOKIE_NAME, language, max_age=365 * 24 * 3600, samesite="Lax")
    return response


@login_required
@require_POST
def appearance(request):
    """Save the user's own look (JSON body: mode, color, sidebar, radius; empty = follow default)."""
    try:
        data = json.loads(request.body or b"{}")
        cleaned = theme.clean(data)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": "invalid appearance"}, status=400)
    services.set_appearance(request.user, cleaned, origin=str(data.get("origin") or "")[:40])
    return JsonResponse({"appearance": cleaned})
