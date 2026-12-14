from django import forms
from django.conf import settings
from django.contrib.auth import forms as auth_forms
from django.utils.translation import gettext_lazy as _

from .models import User


class LoginForm(forms.Form):
    email = forms.EmailField(
        label=_("Email"),
        widget=forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True, "class": "form-control"}),
    )
    password = forms.CharField(
        label=_("Password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password", "class": "form-control"}),
    )


class OTPForm(forms.Form):
    token = forms.CharField(
        label=_("6-digit code"),
        min_length=6,
        max_length=6,
        widget=forms.TextInput(
            attrs={
                "autocomplete": "one-time-code",
                "inputmode": "numeric",
                "pattern": "[0-9]{6}",
                "autofocus": True,
                "class": "form-control form-control-lg text-center",
                "placeholder": "000000",
            }
        ),
    )

    def clean_token(self):
        token = self.cleaned_data["token"].strip().replace(" ", "")
        if not token.isdigit():
            raise forms.ValidationError(_("Enter the 6 digits from your authenticator app."))
        return token


class ConfirmPasswordForm(forms.Form):
    password = forms.CharField(
        label=_("Your password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password", "class": "form-control"}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not self.user.check_password(password):
            raise forms.ValidationError(_("The password is not correct."))
        return password


class _ClearsForcedChange:
    """After a new password is set, the user no longer has to change it."""

    def save(self, commit=True):
        user = super().save(commit=False)
        user.must_change_password = False
        if commit:
            user.save()
        return user


class SetPasswordForm(_ClearsForcedChange, auth_forms.SetPasswordForm):
    pass


class PasswordChangeForm(_ClearsForcedChange, auth_forms.PasswordChangeForm):
    pass


class PasswordResetForm(auth_forms.PasswordResetForm):
    """Reset links only for active users. The email is sent by Celery."""

    def get_users(self, email):
        users = User.objects.filter(email__iexact=email.strip(), status=User.Status.ACTIVE)
        return (user for user in users if user.has_usable_password())

    def send_mail(
        self,
        subject_template_name,
        email_template_name,
        context,
        from_email,
        to_email,
        html_email_template_name=None,
    ):
        from apps.core.emails import queue_email

        queue_email(
            to_email,
            "password_reset",
            {
                "full_name": context["user"].full_name,
                "reset_url": "{protocol}://{domain}".format(**context)
                + _reset_path(context["uid"], context["token"]),
                "hours": settings.PASSWORD_RESET_TIMEOUT // 3600,
            },
            language=context["user"].language or None,
        )


def _reset_path(uid, token):
    from django.urls import reverse

    return reverse("accounts:password_reset_confirm", kwargs={"uidb64": uid, "token": token})


class ProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["full_name", "mobile", "avatar", "language", "timezone"]
        widgets = {
            "full_name": forms.TextInput(attrs={"class": "form-control"}),
            "mobile": forms.TextInput(attrs={"class": "form-control"}),
            "avatar": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/*"}),
            "language": forms.Select(attrs={"class": "form-select"}),
            "timezone": forms.TextInput(attrs={"class": "form-control", "placeholder": "Asia/Dhaka"}),
        }
        labels = {
            "full_name": _("Full name"),
            "mobile": _("Mobile"),
            "avatar": _("Photo"),
            "language": _("Language"),
            "timezone": _("Timezone"),
        }
        help_texts = {
            "language": _("Empty = the company's language."),
            "timezone": _("Empty = the company's timezone."),
        }

    def clean_timezone(self):
        import zoneinfo

        value = self.cleaned_data["timezone"].strip()
        if value:
            try:
                zoneinfo.ZoneInfo(value)
            except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
                raise forms.ValidationError(_("Unknown timezone. Example: Asia/Dhaka")) from exc
        return value

    def clean_avatar(self):
        avatar = self.cleaned_data.get("avatar")
        if avatar and hasattr(avatar, "size") and avatar.size > 2 * 1024 * 1024:
            raise forms.ValidationError(_("The photo must be smaller than 2 MB."))
        return avatar


class NotificationPrefsForm(forms.Form):
    """My profile: how notifications reach me (User.notification_prefs)."""

    sound = forms.BooleanField(label=_("Play a short sound"), required=False)
    desktop = forms.BooleanField(label=_("Desktop pop-up when this tab is in the background"), required=False)
    email_task_assigned = forms.BooleanField(label=_("Email me when someone gives me a task"), required=False)
    email_task_reminder = forms.BooleanField(label=_("Email me task reminders"), required=False)

    def __init__(self, *args, user, **kwargs):
        kwargs.setdefault("initial", user.notification_settings())
        super().__init__(*args, **kwargs)
        self.user = user

    def save(self) -> dict:
        prefs = {key: bool(self.cleaned_data.get(key)) for key in self.fields}
        self.user.notification_prefs = prefs
        self.user.save(update_fields=["notification_prefs", "updated_at"])
        return prefs
