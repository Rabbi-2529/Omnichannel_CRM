"""Root panel forms."""

import datetime as dt

from django import forms
from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.files.storage import default_storage
from django.db import models
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.channels import meta_login
from apps.companies.models import FEATURES, LIMIT_LABELS, Company, Plan
from apps.core import platform
from apps.core.choices import country_choices, timezone_choices
from apps.core.models import PlatformSettings
from apps.rbac.models import Permission, Role
from apps.rbac.permissions import ROOT

MAX_LOGO_BYTES = 2 * 1024 * 1024


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


def _check_logo(logo):
    if logo and hasattr(logo, "size") and logo.size > MAX_LOGO_BYTES:
        raise forms.ValidationError(_("The logo must be smaller than 2 MB."))
    return logo


def _today_in(tz_name: str) -> dt.date:
    import zoneinfo

    try:
        return timezone.now().astimezone(zoneinfo.ZoneInfo(tz_name)).date()
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return timezone.localdate()


# --- Companies ------------------------------------------------------------------------------------
class CompanyCreateForm(forms.Form):
    """Plan section 3.1: the company, its plan and its owner in one form."""

    name = forms.CharField(label=_("Company name"), max_length=150)
    slug = forms.SlugField(
        label=_("Short name"),
        max_length=60,
        required=False,
        help_text=_("Used in links and the chat widget. Empty = made from the name."),
    )
    business_type = forms.CharField(label=_("Business type"), max_length=100, required=False)
    email = forms.EmailField(label=_("Company email"))
    phone = forms.CharField(label=_("Company phone"), max_length=30)
    address = forms.CharField(label=_("Address"), required=False, widget=forms.Textarea(attrs={"rows": 2}))
    country = forms.ChoiceField(label=_("Country"), choices=country_choices, initial="BD")
    timezone = forms.ChoiceField(label=_("Timezone"), choices=timezone_choices, initial="Asia/Dhaka")
    language = forms.ChoiceField(label=_("Language"), choices=settings.LANGUAGES, initial="en")
    logo = forms.ImageField(label=_("Logo"), required=False)

    plan = forms.ModelChoiceField(label=_("Plan"), queryset=Plan.objects.none(), empty_label=None)
    status = forms.ChoiceField(
        label=_("Start as"),
        choices=[("trial", _("Free trial")), ("active", _("Paid (active)"))],
        initial="trial",
        widget=forms.RadioSelect(attrs={"class": "form-selectgroup-input"}),
    )
    trial_days = forms.IntegerField(label=_("Trial days"), min_value=1, max_value=365, required=False)
    ends_at = forms.DateField(
        label=_("Paid until"),
        required=False,
        widget=DateInput(),
        help_text=_("Empty = no end date."),
    )
    max_users = forms.IntegerField(
        label=_("Users allowed"),
        min_value=1,
        required=False,
        help_text=_("Empty = the plan's limit."),
    )
    root_notes = forms.CharField(
        label=_("Root notes"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text=_("Only root users see these."),
    )

    owner_name = forms.CharField(label=_("Full name"), max_length=150)
    owner_email = forms.EmailField(label=_("Email (login)"))
    owner_mobile = forms.CharField(label=_("Mobile"), max_length=30)
    owner_access = forms.ChoiceField(
        label=_("How the owner gets in"),
        choices=[
            ("invite", _("Send an invite link to choose a password (recommended)")),
            ("password", _("Set a password now (they must change it at first login)")),
        ],
        initial="invite",
        widget=forms.RadioSelect(attrs={"class": "form-selectgroup-input"}),
    )
    owner_password = forms.CharField(
        label=_("Password"),
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    send_welcome = forms.BooleanField(label=_("Send the welcome email now"), required=False, initial=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = Plan.objects.filter(is_active=True)
        self.fields["trial_days"].initial = platform.value("default_trial_days")

    def clean_slug(self):
        slug = slugify(self.cleaned_data["slug"] or "")
        if slug and Company.objects.filter(slug=slug).exists():
            raise forms.ValidationError(_("This short name is already used."))
        return slug

    def clean_owner_email(self):
        email = User.objects.normalize_email(self.cleaned_data["owner_email"])
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("A user with this email already exists."))
        return email

    def clean_logo(self):
        return _check_logo(self.cleaned_data.get("logo"))

    def clean(self):
        data = super().clean()
        if data.get("owner_access") == "password":
            password = data.get("owner_password") or ""
            if not password:
                self.add_error("owner_password", _("Type a password, or choose the invite link."))
            else:
                probe = User(email=data.get("owner_email") or "", full_name=data.get("owner_name") or "")
                try:
                    validate_password(password, probe)
                except forms.ValidationError as error:
                    self.add_error("owner_password", error)
        if data.get("status") == "trial" and not data.get("trial_days"):
            self.add_error("trial_days", _("How many days should the trial last?"))
        ends_at = data.get("ends_at")
        if data.get("status") == "active" and ends_at and ends_at < _today_in(data.get("timezone") or ""):
            self.add_error("ends_at", _("The end date must be in the future."))
        return data


class CompanyEditForm(forms.ModelForm):
    country = forms.ChoiceField(label=_("Country"))
    timezone = forms.ChoiceField(label=_("Timezone"), choices=timezone_choices)

    class Meta:
        model = Company
        fields = [
            "name",
            "slug",
            "business_type",
            "email",
            "phone",
            "address",
            "country",
            "timezone",
            "language",
            "logo",
            "root_notes",
        ]
        labels = {
            "name": _("Company name"),
            "slug": _("Short name"),
            "business_type": _("Business type"),
            "email": _("Company email"),
            "phone": _("Company phone"),
            "address": _("Address"),
            "language": _("Language"),
            "logo": _("Logo"),
            "root_notes": _("Root notes"),
        }
        help_texts = {"slug": _("Changing it changes the chat widget link of this company.")}
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "root_notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["country"].choices = country_choices(self.instance.country)

    def clean_logo(self):
        return _check_logo(self.cleaned_data.get("logo"))


class CompanyPlanForm(forms.Form):
    plan = forms.ModelChoiceField(label=_("Plan"), queryset=Plan.objects.none(), empty_label=None)

    def __init__(self, *args, company: Company, **kwargs):
        self.company = company
        initial = kwargs.setdefault("initial", {})
        initial["plan"] = company.plan_id
        super().__init__(*args, **kwargs)
        self.fields["plan"].queryset = Plan.objects.filter(is_active=True) | Plan.objects.filter(
            pk=company.plan_id
        )
        for name in Plan.LIMIT_FIELDS:
            self.fields[f"limit_{name}"] = forms.IntegerField(
                label=LIMIT_LABELS[name],
                min_value=0,
                required=False,
                initial=company.limit_overrides.get(name),
                help_text=_("Empty = the plan's limit."),
            )

    def limit_overrides(self) -> dict:
        return {
            name: self.cleaned_data[f"limit_{name}"]
            for name in Plan.LIMIT_FIELDS
            if self.cleaned_data.get(f"limit_{name}") is not None
        }


class SubscriptionForm(forms.Form):
    kind = forms.ChoiceField(
        label=_("Type"),
        choices=[("paid", _("Paid")), ("trial", _("Trial"))],
        widget=forms.RadioSelect(attrs={"class": "form-selectgroup-input"}),
    )
    ends_at = forms.DateField(
        label=_("Ends on"), required=False, widget=DateInput(), help_text=_("Paid: empty = no end date.")
    )
    price = forms.DecimalField(label=_("Price"), required=False, min_value=0, max_digits=12, decimal_places=2)
    note = forms.CharField(
        label=_("Note"),
        max_length=255,
        required=False,
        help_text=_("For example: paid by bank transfer, receipt 1234."),
    )

    def __init__(self, *args, company: Company, **kwargs):
        self.company = company
        super().__init__(*args, **kwargs)

    def clean(self):
        data = super().clean()
        ends_at = data.get("ends_at")
        if data.get("kind") == "trial" and not ends_at:
            self.add_error("ends_at", _("A trial needs an end date."))
        if ends_at and ends_at < _today_in(self.company.timezone):
            self.add_error("ends_at", _("The end date must be in the future."))
        return data


class ReasonForm(forms.Form):
    reason = forms.CharField(label=_("Reason"), max_length=255, required=False)


# --- Plans ----------------------------------------------------------------------------------------
class PlanForm(forms.ModelForm):
    feature_list = forms.MultipleChoiceField(
        label=_("Features"),
        choices=list(FEATURES.items()),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )

    class Meta:
        model = Plan
        fields = [
            "name",
            "code",
            "price_monthly",
            "price_yearly",
            "max_users",
            "max_channels",
            "max_contacts",
            "monthly_messages",
            "storage_mb",
            "sort_order",
            "is_active",
        ]
        labels = {
            "name": _("Name"),
            "code": _("Code"),
            "price_monthly": _("Price a month"),
            "price_yearly": _("Price a year"),
            "sort_order": _("Order in lists"),
            "is_active": _("Can be chosen for companies"),
            **LIMIT_LABELS,
        }
        help_texts = {"code": _("Short unique name, e.g. growth. It cannot be changed later.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["feature_list"].initial = [k for k, on in (self.instance.features or {}).items() if on]
        if self.instance.pk:
            self.fields["code"].disabled = True
            self.fields["code"].help_text = ""

    def save(self, commit=True):
        plan = super().save(commit=False)
        plan.features = dict.fromkeys(self.cleaned_data.get("feature_list", []), True)
        if commit:
            plan.save()
        return plan


# --- Root staff and roles ---------------------------------------------------------------------------
def root_roles():
    return Role.objects.filter(company__isnull=True).order_by("name")


class RootUserForm(forms.Form):
    full_name = forms.CharField(label=_("Full name"), max_length=150)
    email = forms.EmailField(label=_("Email (login)"))
    mobile = forms.CharField(label=_("Mobile"), max_length=30, required=False)
    role = forms.ModelChoiceField(label=_("Root role"), queryset=Role.objects.none(), empty_label=None)

    def __init__(self, *args, user: User | None = None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        self.fields["role"].queryset = root_roles()
        self.fields["role"].label_from_instance = lambda role: role.display_name
        if user is not None:
            self.fields["email"].disabled = True
            self.fields["email"].help_text = _("The login email cannot be changed here.")

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        if self.user is None and User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("A user with this email already exists."))
        return email


class RootRoleForm(forms.ModelForm):
    permissions = forms.ModelMultipleChoiceField(
        label=_("Permissions"),
        queryset=Permission.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
    )

    class Meta:
        model = Role
        fields = ["name", "permissions"]
        labels = {"name": _("Name")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["permissions"].queryset = Permission.objects.filter(level=ROOT).order_by("sort_order")
        self.fields["permissions"].label_from_instance = _permission_label

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = Role.objects.filter(company__isnull=True, name__iexact=name).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError(_("A root role with this name already exists."))
        return name


def _permission_label(permission) -> str:
    from apps.rbac.permissions import PERMISSIONS_BY_CODE

    definition = PERMISSIONS_BY_CODE.get(permission.code)
    return str(definition.label) if definition else permission.label


# --- Platform settings ----------------------------------------------------------------------------
def _https_urls(db_field, **kwargs):
    """Web addresses typed without a scheme get https:// (Django 6's default, said here now)."""
    if isinstance(db_field, models.URLField):
        kwargs.setdefault("assume_scheme", "https")
    return db_field.formfield(**kwargs)


MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_FAVICON_BYTES = 512 * 1024
IMAGE_TYPES = "image/png,image/jpeg,image/webp,image/gif,image/x-icon,image/vnd.microsoft.icon"


class PlatformSettingsForm(forms.ModelForm):
    SECRET_FIELDS = (
        "smtp_password",
        "sms_api_key",
        "meta_app_secret",
        "bkash_app_secret",
        "bkash_password",
        "sslcommerz_store_password",
    )
    FILE_FIELDS = ("logo", "favicon")

    smtp_password = forms.CharField(
        label=_("SMTP password"),
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    sms_api_key = forms.CharField(
        label=_("SMS API key"),
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
    )
    meta_app_secret = forms.CharField(
        label=_("App secret"), required=False, widget=forms.PasswordInput(attrs={"autocomplete": "off"})
    )
    bkash_app_secret = forms.CharField(
        label=_("bKash app secret"), required=False, widget=forms.PasswordInput(attrs={"autocomplete": "off"})
    )
    bkash_password = forms.CharField(
        label=_("bKash password"),
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )
    sslcommerz_store_password = forms.CharField(
        label=_("SSLCommerz store password"),
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
    )
    clear_smtp_password = forms.BooleanField(label=_("Remove the saved SMTP password"), required=False)
    clear_sms_api_key = forms.BooleanField(label=_("Remove the saved SMS API key"), required=False)
    remove_logo = forms.BooleanField(label=_("Remove the logo"), required=False)
    remove_favicon = forms.BooleanField(label=_("Remove the tab icon"), required=False)

    class Meta:
        model = PlatformSettings
        formfield_callback = _https_urls
        fields = [
            "brand_name",
            "logo",
            "logo_has_name",
            "favicon",
            "support_email",
            "support_phone",
            "smtp_host",
            "smtp_port",
            "smtp_username",
            "smtp_password",
            "smtp_security",
            "from_email",
            "sms_api_url",
            "sms_api_key",
            "sms_sender_id",
            "meta_app_id",
            "meta_app_secret",
            "default_trial_days",
            "closed_retention_days",
            "bkash_enabled",
            "bkash_sandbox",
            "bkash_app_key",
            "bkash_app_secret",
            "bkash_username",
            "bkash_password",
            "sslcommerz_enabled",
            "sslcommerz_sandbox",
            "sslcommerz_store_id",
            "sslcommerz_store_password",
            "invoice_from",
            "grace_days",
        ]
        widgets = {
            "invoice_from": forms.Textarea(attrs={"rows": 3}),
            "logo": forms.FileInput(attrs={"accept": IMAGE_TYPES}),
            "favicon": forms.FileInput(attrs={"accept": IMAGE_TYPES}),
        }
        labels = {
            "brand_name": _("Brand name"),
            "logo": _("Logo"),
            "logo_has_name": _("The logo already shows the name"),
            "favicon": _("Browser tab icon"),
            "support_email": _("Support email"),
            "support_phone": _("Support phone"),
            "smtp_host": _("SMTP server"),
            "smtp_port": _("SMTP port"),
            "smtp_username": _("SMTP username"),
            "smtp_security": _("Encryption"),
            "from_email": _("Send emails from"),
            "sms_api_url": _("SMS API URL"),
            "sms_sender_id": _("SMS sender ID"),
            "meta_app_id": _("App ID"),
            "default_trial_days": _("Trial days for new companies"),
            "closed_retention_days": _("Days to keep a closed company's data"),
            "bkash_enabled": _("On"),
            "bkash_sandbox": _("Sandbox"),
            "bkash_app_key": _("bKash app key"),
            "bkash_username": _("bKash username"),
            "sslcommerz_enabled": _("On"),
            "sslcommerz_sandbox": _("Sandbox"),
            "sslcommerz_store_id": _("SSLCommerz store ID"),
            "invoice_from": _("Invoices come from"),
            "grace_days": _("Grace days"),
        }
        help_texts = {
            "brand_name": _(
                "Shown in the menu, page titles and emails. Empty = the name in the server settings."
            ),
            "logo": _(
                "PNG, JPG, WebP or GIF, at most 2 MB. Shown in the menu, on the login page and in emails. "
                "A square logo sits next to the name; a wide one can replace it (tick the box below)."
            ),
            "logo_has_name": _("Then the name is not written next to it."),
            "favicon": _("A small square image, at most 512 KB (an .ico works too). Empty = the logo."),
            "smtp_host": _("Empty = the email setting of the server (.env)."),
            "from_email": _(
                "For example: Omnichannel CRM <no-reply@example.com>. Empty = the server setting."
            ),
            "sms_api_url": _("Used for login codes and alerts by SMS, and as the default SMS channel."),
            "meta_app_id": _("Empty = the app in the server settings (.env), if any."),
            "closed_retention_days": _("After this, the company and all its data are deleted for good."),
            "invoice_from": _(
                "Name, address, VAT / BIN number: one per line, printed at the top of invoices."
            ),
            "grace_days": _("Days a company keeps working after its paid period ends."),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Secrets are never sent back to the browser; an empty field keeps the saved value.
        self._saved_secrets = {name: getattr(self.instance, name, "") or "" for name in self.SECRET_FIELDS}
        self._saved_files = {name: getattr(self.instance, name).name or "" for name in self.FILE_FIELDS}
        for name in self.SECRET_FIELDS:
            self.initial.pop(name, None)
            saved = bool(self._saved_secrets[name])
            self.fields[name].help_text = _("Saved. Leave empty to keep it.") if saved else ""

    def _image(self, name: str, limit: int, message: str):
        image = self.cleaned_data.get(name)
        if image and hasattr(image, "size") and image.size > limit:
            raise forms.ValidationError(message)
        return image

    def clean_logo(self):
        return self._image("logo", MAX_LOGO_BYTES, _("The logo must be smaller than 2 MB."))

    def clean_favicon(self):
        return self._image("favicon", MAX_FAVICON_BYTES, _("The tab icon must be smaller than 512 KB."))

    def clean_meta_app_id(self):
        value = self.cleaned_data["meta_app_id"].strip()
        if value and not (value.isascii() and value.isdigit()):
            raise forms.ValidationError(_("The App ID has only digits."))
        return value

    def _check_meta_app(self, data) -> None:
        app_id, typed = data.get("meta_app_id"), data.get("meta_app_secret")
        secret = typed or self._saved_secrets["meta_app_secret"]
        if "meta_app_id" in self.errors:
            return
        if typed and not app_id:
            self.add_error("meta_app_id", _("Type the App ID too."))
        elif app_id and not secret:
            self.add_error("meta_app_secret", _("Type the App secret too."))
        elif (
            app_id
            and (typed or "meta_app_id" in self.changed_data)
            and not meta_login.app_accepted(app_id, secret)
        ):
            self.add_error(
                "meta_app_secret",
                _("Facebook does not accept this App ID and App secret together. Copy both again."),
            )

    def clean_default_trial_days(self):
        value = self.cleaned_data["default_trial_days"]
        if not 1 <= value <= 365:
            raise forms.ValidationError(_("Choose between 1 and 365 days."))
        return value

    def clean(self):
        data = super().clean()
        self._check_meta_app(data)
        saved = self._saved_secrets
        if data.get("bkash_enabled"):
            secret = data.get("bkash_app_secret") or saved.get("bkash_app_secret")
            password = data.get("bkash_password") or saved.get("bkash_password")
            if not (data.get("bkash_app_key") and secret and data.get("bkash_username") and password):
                self.add_error("bkash_enabled", _("Fill in all four bKash details to turn it on."))
        if data.get("sslcommerz_enabled"):
            password = data.get("sslcommerz_store_password") or saved.get("sslcommerz_store_password")
            if not (data.get("sslcommerz_store_id") and password):
                self.add_error("sslcommerz_enabled", _("Fill in the store ID and password to turn it on."))
        return data

    def clean_grace_days(self):
        value = self.cleaned_data["grace_days"]
        if not 0 <= value <= 60:
            raise forms.ValidationError(_("Choose between 0 and 60 days."))
        return value

    def clean_closed_retention_days(self):
        value = self.cleaned_data["closed_retention_days"]
        if value < 7:
            raise forms.ValidationError(_("Keep the data at least 7 days."))
        return value

    def save(self, commit=True):
        row = super().save(commit=False)
        for name in self.SECRET_FIELDS:
            if self.cleaned_data.get(f"clear_{name}"):
                setattr(row, name, "")
            elif not self.cleaned_data.get(name):
                setattr(row, name, self._saved_secrets[name])
        if not row.meta_app_id:
            row.meta_app_secret = ""
        for name in self.FILE_FIELDS:
            if self.cleaned_data.get(f"remove_{name}") and name not in self.files:
                setattr(row, name, None)
        if commit:
            row.save()
            self.delete_old_files()
        return row

    def delete_old_files(self) -> None:
        """After saving: a replaced or removed logo / tab icon is deleted from the disk."""
        for name, old in self._saved_files.items():
            if old and old != (getattr(self.instance, name).name or ""):
                default_storage.delete(old)

    def changed_fields(self) -> list[str]:
        """Names for the audit log (never values)."""
        flags = {"clear_smtp_password", "clear_sms_api_key", "remove_logo", "remove_favicon"}
        changed = set(self.changed_data) - flags
        for name in self.SECRET_FIELDS:
            if self.cleaned_data.get(f"clear_{name}"):
                changed.add(name)
        for name in self.FILE_FIELDS:
            if self.cleaned_data.get(f"remove_{name}") and self._saved_files[name]:
                changed.add(name)
        return sorted(changed)


# --- Audit log ------------------------------------------------------------------------------------
AUDIT_GROUPS = [
    ("", _("Everything")),
    ("company.", _("Companies")),
    ("plan.", _("Plans")),
    ("billing.", _("Billing")),
    ("impersonation.", _("Log in as")),
    ("user.", _("Users")),
    ("root_user.", _("Root staff")),
    ("root_role.", _("Root roles")),
    ("settings.", _("Settings")),
]


class AuditFilterForm(forms.Form):
    q = forms.CharField(label=_("Search"), required=False)
    group = forms.ChoiceField(label=_("Type"), choices=AUDIT_GROUPS, required=False)
    date_from = forms.DateField(label=_("From"), required=False, widget=DateInput())
    date_to = forms.DateField(label=_("To"), required=False, widget=DateInput())
    company = forms.UUIDField(required=False, widget=forms.HiddenInput)
