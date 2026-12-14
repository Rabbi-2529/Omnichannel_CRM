from axes.signals import user_locked_out
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from apps.core.utils import get_client_ip, get_user_agent

from .models import LoginLog


def _create(request, event, *, user=None, email="", reason=""):
    LoginLog.objects.create(
        user=user,
        email=(email or getattr(user, "email", "") or "")[:254],
        event=event,
        reason=reason,
        ip_address=get_client_ip(request),
        user_agent=get_user_agent(request),
    )


@receiver(user_logged_in, dispatch_uid="accounts_login_log")
def on_login(sender, request, user, **kwargs):
    reason = "login_as" if getattr(request, "_impersonation_login", False) else ""
    _create(request, LoginLog.Event.LOGIN, user=user, reason=reason)


@receiver(user_logged_out, dispatch_uid="accounts_logout_log")
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        _create(request, LoginLog.Event.LOGOUT, user=user)


@receiver(user_login_failed, dispatch_uid="accounts_failed_log")
def on_failed(sender, credentials, request=None, **kwargs):
    _create(
        request, LoginLog.Event.FAILED, email=credentials.get("email") or credentials.get("username") or ""
    )


@receiver(user_locked_out, dispatch_uid="accounts_locked_log")
def on_locked(sender, request, username, ip_address, **kwargs):
    _create(request, LoginLog.Event.LOCKED, email=username or "")
