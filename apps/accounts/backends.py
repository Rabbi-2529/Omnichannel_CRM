from django.contrib.auth.backends import ModelBackend

from .models import User


class EmailBackend(ModelBackend):
    """Log in with email + password. Only users with status Active can log in.
    Company status (suspended, expired, ...) is checked after login by apps.accounts.services."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        email = username or kwargs.get("email")
        if not email or password is None:
            return None
        try:
            user = User.objects.select_related("company", "role").get(
                email__iexact=User.objects.normalize_email(email)
            )
        except User.DoesNotExist:
            User().set_password(password)  # same time spent as for a real user
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None

    def get_user(self, user_id):
        user = User.objects.select_related("company", "role").filter(pk=user_id).first()
        if user is not None and self.user_can_authenticate(user):
            return user
        return None
