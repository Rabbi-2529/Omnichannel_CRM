"""Permission checks for views.

@company_required
@require_perm("contacts.export")
def export(request): ...

class ExportView(CompanyRequiredMixin, PermRequiredMixin, View):
    required_perms = ("contacts.export",)
"""

from functools import wraps

from django.core.exceptions import PermissionDenied


def _allowed(user, codes, require_all):
    if not user.is_authenticated:
        return False
    checks = [user.can(code) for code in codes]
    return all(checks) if require_all else any(checks)


def require_perm(*codes, require_all=True):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not _allowed(request.user, codes, require_all):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


class PermRequiredMixin:
    required_perms: tuple[str, ...] = ()
    require_all = True

    def dispatch(self, request, *args, **kwargs):
        if self.required_perms and not _allowed(request.user, self.required_perms, self.require_all):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)
