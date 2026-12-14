"""Forms of the company settings pages."""

import datetime as dt
from itertools import groupby

from django import forms
from django.contrib.auth import password_validation
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.companies.models import Company, CompanySettings
from apps.core.choices import country_choices, timezone_choices
from apps.core.forms import TenantModelForm
from apps.rbac.models import Permission, Role, Team
from apps.rbac.permissions import COMPANY, PERMISSIONS_BY_CODE

MAX_LOGO_BYTES = 2 * 1024 * 1024


# --- Company profile ------------------------------------------------------------------------------
class CompanyProfileForm(forms.ModelForm):
    country = forms.ChoiceField(label=_("Country"))
    timezone = forms.ChoiceField(label=_("Timezone"), choices=timezone_choices)
    require_2fa = forms.BooleanField(
        label=_("Everyone must use two-factor login"),
        required=False,
        help_text=_("Users without it are asked to set it up at their next login."),
    )
    default_country_code = forms.RegexField(
        label=_("Default country code"),
        regex=r"^\d{1,4}$",
        max_length=4,
        help_text=_("Used for phone numbers typed without one, e.g. 880 for Bangladesh."),
        error_messages={"invalid": _("Digits only, e.g. 880.")},
    )

    class Meta:
        model = Company
        fields = [
            "name",
            "business_type",
            "email",
            "phone",
            "address",
            "country",
            "timezone",
            "language",
            "logo",
        ]
        labels = {
            "name": _("Company name"),
            "business_type": _("Business type"),
            "email": _("Company email"),
            "phone": _("Company phone"),
            "address": _("Address"),
            "language": _("Language"),
            "logo": _("Logo"),
        }
        help_texts = {
            "timezone": _("Times in the CRM are shown in this timezone unless a user chose their own."),
            "language": _("For users who did not choose their own, and for emails."),
        }
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["country"].choices = country_choices(self.instance.country)
        company_settings: CompanySettings = self.instance.settings
        self.fields["require_2fa"].initial = company_settings.require_2fa
        self.fields["default_country_code"].initial = company_settings.default_country_code

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        if logo and hasattr(logo, "size") and logo.size > MAX_LOGO_BYTES:
            raise forms.ValidationError(_("The logo must be smaller than 2 MB."))
        return logo

    SETTINGS_FIELDS = ("require_2fa", "default_country_code")


# --- Business hours -------------------------------------------------------------------------------
WEEKDAYS = [
    ("sun", _("Sunday")),
    ("mon", _("Monday")),
    ("tue", _("Tuesday")),
    ("wed", _("Wednesday")),
    ("thu", _("Thursday")),
    ("fri", _("Friday")),
    ("sat", _("Saturday")),
]


class BusinessHoursForm(forms.Form):
    """One opening time per day, plus holidays (closed all day). Fields: <day>_open, <day>_from,
    <day>_to; holidays come as the lists holiday_date / holiday_name."""

    def __init__(self, *args, company_settings: CompanySettings, **kwargs):
        self.company_settings = company_settings
        super().__init__(*args, **kwargs)
        hours = company_settings.business_hours or {}
        for key, label in WEEKDAYS:
            ranges = hours.get(key) or []
            start, end = (ranges[0] if ranges else ["10:00", "18:00"])[:2]
            self.fields[f"{key}_open"] = forms.BooleanField(label=label, required=False, initial=bool(ranges))
            self.fields[f"{key}_from"] = forms.TimeField(
                required=False, initial=start, widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M")
            )
            self.fields[f"{key}_to"] = forms.TimeField(
                required=False, initial=end, widget=forms.TimeInput(attrs={"type": "time"}, format="%H:%M")
            )
        self.holidays = list(company_settings.holidays or [])
        self.holiday_errors = []

    def days(self):
        return [
            {
                "key": key,
                "label": label,
                "open": self[f"{key}_open"],
                "from": self[f"{key}_from"],
                "to": self[f"{key}_to"],
            }
            for key, label in WEEKDAYS
        ]

    def clean(self):
        cleaned = super().clean()
        hours = {}
        for key, _label in WEEKDAYS:
            if not cleaned.get(f"{key}_open"):
                hours[key] = []
                continue
            start, end = cleaned.get(f"{key}_from"), cleaned.get(f"{key}_to")
            if not start or not end:
                self.add_error(f"{key}_from", _("Give the opening and closing time."))
                continue
            if end <= start:
                self.add_error(f"{key}_to", _("Closing must be after opening."))
                continue
            hours[key] = [[start.strftime("%H:%M"), end.strftime("%H:%M")]]
        cleaned["business_hours"] = hours

        holidays, seen = [], set()
        dates = self.data.getlist("holiday_date") if hasattr(self.data, "getlist") else []
        names = self.data.getlist("holiday_name") if hasattr(self.data, "getlist") else []
        for raw_date, name in zip(dates, names, strict=False):
            raw_date, name = raw_date.strip(), name.strip()[:100]
            if not raw_date and not name:
                continue
            try:
                day = dt.date.fromisoformat(raw_date)
            except ValueError:
                self.holiday_errors.append(_("Every holiday needs a date."))
                continue
            if day.isoformat() in seen:
                continue
            seen.add(day.isoformat())
            holidays.append({"date": day.isoformat(), "name": name})
        holidays.sort(key=lambda item: item["date"])
        self.holidays = holidays
        if self.holiday_errors:
            raise forms.ValidationError(self.holiday_errors[0])
        cleaned["holidays"] = holidays
        return cleaned


# --- Users ----------------------------------------------------------------------------------------
class CompanyUserForm(forms.Form):
    ACCESS_INVITE = "invite"
    ACCESS_PASSWORD = "password"  # noqa: S105 (a choice value, not a password)

    full_name = forms.CharField(label=_("Full name"), max_length=150)
    email = forms.EmailField(label=_("Email (login)"))
    mobile = forms.CharField(label=_("Mobile"), max_length=30, required=False)
    role = forms.ModelChoiceField(label=_("Role"), queryset=Role.objects.none(), empty_label=None)
    teams = forms.ModelMultipleChoiceField(
        label=_("Teams"),
        queryset=Team.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"data-placeholder": _("No team")}),
    )
    max_open_chats = forms.IntegerField(
        label=_("Max open chats"),
        min_value=1,
        max_value=200,
        initial=10,
        help_text=_("Auto-assign gives this person no more open conversations than this."),
    )
    access = forms.ChoiceField(
        label=_("How they get in"),
        choices=[
            (ACCESS_INVITE, _("Send an invite link to choose a password (recommended)")),
            (ACCESS_PASSWORD, _("Set a password now (they must change it at first login)")),
        ],
        initial=ACCESS_INVITE,
        widget=forms.RadioSelect,
    )
    password = forms.CharField(
        label=_("Password"),
        required=False,
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
    )

    def __init__(self, *args, company: Company, roles, user: User | None = None, **kwargs):
        self.company = company
        self.user = user
        super().__init__(*args, **kwargs)
        role_ids = [role.pk for role in roles]
        if user is not None and user.role_id and user.role_id not in role_ids:
            role_ids.append(user.role_id)  # keep showing a role the editor cannot give
        self.fields["role"].queryset = Role.objects.filter(company=company, pk__in=role_ids).order_by("name")
        self.fields["role"].label_from_instance = lambda role: role.display_name
        self.fields["teams"].queryset = Team.objects.for_company(company).order_by("name")
        if user is not None:  # editing: email and the way in cannot change here
            self.fields["email"].disabled = True
            self.fields["email"].help_text = _("The login email cannot be changed.")
            del self.fields["access"]
            del self.fields["password"]

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        if self.user is None and User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError(_("A user with this email already exists."))
        return email

    def clean(self):
        cleaned = super().clean()
        if self.user is None and cleaned.get("access") == self.ACCESS_PASSWORD:
            password = cleaned.get("password")
            if not password:
                self.add_error("password", _("Type a password, or choose the invite link."))
            else:
                probe = User(email=cleaned.get("email", ""), full_name=cleaned.get("full_name", ""))
                try:
                    password_validation.validate_password(password, probe)
                except forms.ValidationError as error:
                    self.add_error("password", error)
        return cleaned


class DeactivateUserForm(forms.Form):
    reassign_to = forms.ModelChoiceField(
        label=_("Give their open work to"),
        queryset=User.objects.none(),
        required=False,
        empty_label=_("Nobody (leave it unassigned)"),
        help_text=_("Their open tasks and the contacts they own."),
    )

    def __init__(self, *args, target: User, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["reassign_to"].queryset = (
            User.objects.filter(company_id=target.company_id, status=User.Status.ACTIVE)
            .exclude(pk=target.pk)
            .order_by("full_name")
        )


class TransferOwnershipForm(forms.Form):
    new_owner = forms.ModelChoiceField(
        label=_("New owner"), queryset=User.objects.none(), empty_label=_("Choose a person")
    )
    password = forms.CharField(
        label=_("Your password"),
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}),
    )

    def __init__(self, *args, owner: User, **kwargs):
        self.owner = owner
        super().__init__(*args, **kwargs)
        self.fields["new_owner"].queryset = (
            User.objects.filter(company_id=owner.company_id, status=User.Status.ACTIVE, is_owner=False)
            .select_related("role")
            .order_by("full_name")
        )
        self.fields["new_owner"].label_from_instance = lambda u: f"{u.full_name} ({u.email})"

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not self.owner.check_password(password):
            raise forms.ValidationError(_("The password is not correct."))
        return password


# --- Roles ----------------------------------------------------------------------------------------
def permission_label(permission) -> str:
    definition = PERMISSIONS_BY_CODE.get(permission.code)
    return str(definition.label) if definition else permission.label


def permission_group(permission) -> str:
    definition = PERMISSIONS_BY_CODE.get(permission.code)
    return str(definition.group) if definition else permission.group


class CompanyRoleForm(forms.Form):
    name = forms.CharField(label=_("Name"), max_length=100)
    permissions = forms.ModelMultipleChoiceField(
        label=_("Permissions"),
        queryset=Permission.objects.none(),
        required=False,
        to_field_name="code",
        widget=forms.CheckboxSelectMultiple,
    )

    def __init__(self, *args, company: Company, role: Role | None = None, **kwargs):
        self.company = company
        self.role = role
        super().__init__(*args, **kwargs)
        self.fields["permissions"].queryset = Permission.objects.filter(level=COMPANY).order_by("sort_order")
        self.fields["permissions"].label_from_instance = permission_label
        if role is not None and role.is_system:
            self.fields["name"].disabled = True

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = Role.objects.filter(company=self.company, name__iexact=name)
        if self.role is not None:
            clash = clash.exclude(pk=self.role.pk)
        if clash.exists():
            raise forms.ValidationError(_("A role with this name already exists."))
        return name

    def permission_groups(self):
        """[(group label, [checkbox, ...]), ...] in the order of apps/rbac/permissions.py."""
        perms = {p.code: p for p in self.fields["permissions"].queryset}
        rows = []
        for checkbox in self["permissions"]:
            permission = perms.get(str(checkbox.data["value"]))
            rows.append((permission_group(permission) if permission else "", checkbox))
        return [(group, [c for _g, c in items]) for group, items in groupby(rows, key=lambda r: r[0])]


# --- Teams ----------------------------------------------------------------------------------------
class TeamForm(TenantModelForm):
    members = forms.ModelMultipleChoiceField(
        label=_("Members"),
        queryset=User.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"data-placeholder": _("Choose people")}),
    )

    class Meta:
        model = Team
        fields = ["name", "lead", "auto_assign"]
        labels = {
            "name": _("Name"),
            "lead": _("Team lead"),
            "auto_assign": _("Auto-assign new conversations"),
        }
        help_texts = {
            "auto_assign": _(
                "New conversations of this team go to its online members in turn (from phase 5)."
            )
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        people = (
            User.objects.filter(company=self.company)
            .exclude(status=User.Status.INACTIVE)
            .order_by("full_name")
        )
        self.fields["lead"].queryset = people
        self.fields["lead"].empty_label = _("No lead")
        self.fields["members"].queryset = people
        if self.instance.pk:
            self.fields["members"].initial = list(self.instance.members.values_list("pk", flat=True))

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        clash = Team.objects.for_company(self.company).filter(name__iexact=name).exclude(pk=self.instance.pk)
        if clash.exists():
            raise forms.ValidationError(_("A team with this name already exists."))
        return name
