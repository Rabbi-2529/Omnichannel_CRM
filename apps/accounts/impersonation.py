"""Root "log in as" a company user (plan section 3.4).

- Needs root permission root.companies.login_as; the target must be an active user of a company
  that may log in. Root users can never be impersonated.
- The browser's session becomes the company user's session. The root user's id (and their
  two-factor device) is kept in the session, so "Return to root" logs root back in without asking
  for the code again.
- Every request re-checks the root user: deactivated or lost the permission = the session ends.
- While impersonating, root cannot change the user's password or two-factor login, or log out
  their other devices (AccountGuardMiddleware blocks those pages), and is not shown as the user
  being online to colleagues.
- Start and end are written to the audit log with the root user's name; every other action taken
  meanwhile carries the root user as "impersonator" too (apps.core.audit reads the session).
"""

from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from django.utils.translation import gettext as _
from django_otp import DEVICE_ID_SESSION_KEY

from apps.core import audit
from apps.core.audit import IMPERSONATOR_SESSION_KEY
from apps.core.realtime import request_session_check, user_group

from .models import User

BACKEND = "apps.accounts.backends.EmailBackend"
DEVICE_KEY = "impersonator_device"
COMPANY_KEY = "impersonated_company"
STARTED_KEY = "impersonation_started"
PERMISSION = "root.companies.login_as"


def impersonator_id(request) -> int | None:
    session = getattr(request, "session", None)
    return session.get(IMPERSONATOR_SESSION_KEY) if session is not None else None


def is_impersonating(request) -> bool:
    return impersonator_id(request) is not None


def valid_impersonator(user_id) -> User | None:
    """The root user behind an impersonated session, if they may still do it."""
    if not user_id:
        return None
    root = User.objects.select_related("role").filter(pk=user_id, level=User.Level.ROOT).first()
    if root is None or not root.is_active or not root.can(PERMISSION):
        return None
    return root


def problem_with(root, target) -> str | None:
    """Why `root` may not log in as `target`, or None."""
    from .services import company_access_problem

    if not root.is_root_user or not root.can(PERMISSION):
        return _("You may not log in as company users.")
    if not target.is_company_user:
        return _("Only company users can be logged in as.")
    if target.status != User.Status.ACTIVE:
        return _("This user is not active.")
    if company_access_problem(target) is not None:
        return _("This company cannot be used now (suspended, closed or expired).")
    return None


def start(request, target: User) -> None:
    root = request.user
    if is_impersonating(request):
        raise PermissionDenied
    problem = problem_with(root, target)
    if problem:
        raise PermissionDenied(problem)

    device_id = request.session.get(DEVICE_ID_SESSION_KEY)
    audit.log(
        "impersonation.started",
        request=request,
        actor=root,
        obj=target,
        company=target.company_id,
        changes={"user": target.email},
    )
    request._impersonation_login = True  # the login log records this login as "login as"
    auth_login(request, target, backend=BACKEND)  # new session: the root session ends here
    request.session[IMPERSONATOR_SESSION_KEY] = root.pk
    request.session[DEVICE_KEY] = device_id
    request.session[COMPANY_KEY] = str(target.company.public_id)
    request.session[STARTED_KEY] = timezone.now().isoformat()
    request_session_check(user_group(root.pk))  # this browser's old root tabs go to the new session


def stop(request) -> tuple[User | None, str | None]:
    """End impersonation and log the root user back in. Returns (root user or None, company id)."""
    root_id = impersonator_id(request)
    if root_id is None:
        return None, None
    target = request.user
    device_id = request.session.get(DEVICE_KEY)
    company_id = request.session.get(COMPANY_KEY)
    root = valid_impersonator(root_id)
    end(request, root_id)

    if root is None:
        auth_logout(request)
        return None, company_id
    auth_login(request, root, backend=BACKEND)
    if device_id and _device_belongs_to(root, device_id):
        request.session[DEVICE_ID_SESSION_KEY] = device_id
    if target.is_authenticated:
        request_session_check(user_group(target.pk))
    return root, company_id


def end(request, root_id) -> None:
    """Write the audit line for the end of an impersonation (also on logout)."""
    target = request.user
    audit.log(
        "impersonation.ended",
        request=request,
        actor=User.objects.filter(pk=root_id).first(),
        impersonator=None,
        obj=target if target.is_authenticated else None,
        company=getattr(target, "company_id", None),
        changes={"started": request.session.get(STARTED_KEY)},
    )


def _device_belongs_to(user, persistent_id) -> bool:
    from django_otp import devices_for_user

    return any(device.persistent_id == persistent_id for device in devices_for_user(user, confirmed=True))
