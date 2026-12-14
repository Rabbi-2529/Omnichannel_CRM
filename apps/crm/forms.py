"""Forms of the CRM pages."""

import datetime as dt

from django import forms
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

from apps.accounts.models import User
from apps.core.forms import TenantModelForm

from . import services
from .models import Account, Activity, Contact, ContactIdentity, ContactImport, CustomField, Tag, Task

DATETIME_WIDGET = {"type": "datetime-local"}


class AjaxModelSelect(forms.Select):
    """A Select2 box that searches the server (data-ajax-url) and renders only the chosen
    option, so a company with 50,000 contacts does not send them all with every form."""

    def __init__(self, url, attrs=None):
        self.url = url
        super().__init__(attrs)

    def get_context(self, name, value, attrs):
        attrs = {**(attrs or {}), "data-ajax-url": str(self.url)}
        return super().get_context(name, value, attrs)

    def optgroups(self, name, value, attrs=None):
        field_choices = self.choices
        queryset = getattr(field_choices, "queryset", None)
        key = getattr(getattr(field_choices, "field", None), "to_field_name", None) or "pk"
        wanted = [v for v in value if v]
        options = [
            self.create_option(name, "", getattr(field_choices.field, "empty_label", "") or "", False, 0)
        ]
        if queryset is not None and wanted:
            try:
                chosen = list(queryset.filter(**{f"{key}__in": wanted}))
            except (ValueError, forms.ValidationError):
                chosen = []
            for index, obj in enumerate(chosen, start=1):
                options.append(
                    self.create_option(
                        name,
                        str(getattr(obj, key)),
                        field_choices.field.label_from_instance(obj),
                        True,
                        index,
                    )
                )
        return [(None, options, 0)]


def _people(company):
    return User.objects.filter(company=company).exclude(status=User.Status.INACTIVE).order_by("full_name")


# --- Custom fields on forms -----------------------------------------------------------------------
def custom_form_field(field: CustomField) -> forms.Field:
    common = {"label": field.label, "required": field.is_required}
    kind = field.field_type
    if kind == CustomField.Type.LONG_TEXT:
        return forms.CharField(widget=forms.Textarea(attrs={"rows": 2}), max_length=5000, **common)
    if kind == CustomField.Type.NUMBER:
        return forms.DecimalField(**common)
    if kind == CustomField.Type.DATE:
        return forms.DateField(widget=forms.DateInput(attrs={"type": "date"}), **common)
    if kind == CustomField.Type.CHOICE:
        return forms.ChoiceField(choices=[("", "—")] + [(c, c) for c in field.choices], **common)
    if kind == CustomField.Type.CHECKBOX:
        return forms.BooleanField(label=field.label, required=False)
    if kind == CustomField.Type.URL:
        return forms.URLField(max_length=500, assume_scheme="https", **common)
    return forms.CharField(max_length=1000, **common)


def to_json(value):
    if isinstance(value, dt.date):
        return value.isoformat()
    if hasattr(value, "as_tuple"):  # Decimal
        number = float(value)
        return int(number) if number.is_integer() else number
    return value


class CustomFieldsMixin:
    """Adds one form field per custom field (named cf_<key>) and collects them into custom_fields."""

    custom_entity = CustomField.Entity.CONTACT

    def add_custom_fields(self, company, values: dict):
        self.custom_defs = list(CustomField.objects.for_company(company).filter(entity=self.custom_entity))
        for definition in self.custom_defs:
            name = f"cf_{definition.key}"
            self.fields[name] = custom_form_field(definition)
            if definition.key in values:
                self.initial[name] = values[definition.key]

    def custom_values(self, existing: dict | None = None) -> dict:
        values = dict(existing or {})
        for definition in self.custom_defs:
            value = to_json(self.cleaned_data.get(f"cf_{definition.key}"))
            if value in (None, ""):
                values.pop(definition.key, None)
            else:
                values[definition.key] = value
        return values

    def custom_bound_fields(self):
        return [self[f"cf_{d.key}"] for d in self.custom_defs]


# --- Contacts -------------------------------------------------------------------------------------
class ContactForm(CustomFieldsMixin, TenantModelForm):
    account = forms.ModelChoiceField(
        label=_("Account"),
        queryset=Account.objects.none(),
        required=False,
        to_field_name="public_id",
        empty_label=_("No account"),
        widget=AjaxModelSelect(reverse_lazy("app:account_lookup")),
    )

    class Meta:
        model = Contact
        fields = ["full_name", "mobile", "email", "account", "owner", "lifecycle_stage", "language", "tags"]
        labels = {
            "full_name": _("Full name"),
            "mobile": _("Mobile"),
            "email": _("Email"),
            "owner": _("Owner"),
            "lifecycle_stage": _("Stage"),
            "language": _("Language"),
            "tags": _("Tags"),
        }
        help_texts = {"mobile": _("With or without the country code.")}
        widgets = {"tags": forms.SelectMultiple(attrs={"data-placeholder": _("No tags")})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account"].queryset = Account.objects.for_company(self.company)
        self.fields["owner"].queryset = _people(self.company)
        self.fields["owner"].empty_label = _("Nobody")
        self.fields["tags"].required = False
        self.fields["language"].required = False
        self.fields["mobile"].help_text = self.Meta.help_texts["mobile"]
        if self.instance.account_id:  # the box shows the chosen account by its public id
            self.initial["account"] = self.instance.account
        self.add_custom_fields(self.company, self.instance.custom_fields or {})

    def clean_mobile(self):
        try:
            mobile = services.normalize_phone(
                self.cleaned_data["mobile"], services.company_region(self.company)
            )
        except ValueError as exc:
            raise forms.ValidationError(_("This mobile number is not valid.")) from exc
        return mobile

    def clean_email(self):
        return (self.cleaned_data.get("email") or "").strip().lower()

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("full_name") and not cleaned.get("mobile") and not cleaned.get("email"):
            raise forms.ValidationError(_("Give at least a name, a mobile number or an email."))
        return cleaned

    def contact_data(self) -> dict:
        data = {
            f: self.cleaned_data.get(f)
            for f in ("full_name", "mobile", "email", "account", "owner", "lifecycle_stage", "language")
        }
        data["language"] = data["language"] or ""
        data["full_name"] = data["full_name"] or data["mobile"] or data["email"]
        data["custom_fields"] = self.custom_values(self.instance.custom_fields)
        return data

    def possible_duplicates(self, exclude=None):
        """Other contacts with the same mobile number or email (shown as a warning, not an error).

        exclude: the contact just saved (a new one has no pk while the form is being checked)."""
        mobile, email = self.cleaned_data.get("mobile"), self.cleaned_data.get("email")
        if not mobile and not email:
            return Contact.objects.none()
        from django.db.models import Q

        query = Q()
        if mobile:
            query |= Q(mobile=mobile)
        if email:
            query |= Q(email=email)
        queryset = Contact.objects.for_company(self.company).alive().filter(query)
        for skip in (self.instance, exclude):
            if skip is not None and skip.pk:
                queryset = queryset.exclude(pk=skip.pk)
        return queryset[:5]


class IdentityForm(TenantModelForm):
    class Meta:
        model = ContactIdentity
        fields = ["channel_type", "external_id", "display_name"]
        labels = {
            "channel_type": _("Channel"),
            "external_id": _("ID on that channel"),
            "display_name": _("Name there"),
        }
        help_texts = {"external_id": _("Phone number, email, page-scoped ID, chat ID, ...")}

    def clean_external_id(self):
        value = self.cleaned_data["external_id"].strip()
        channel = self.cleaned_data.get("channel_type")
        if channel in ("phone", "sms", "whatsapp"):
            try:
                value = services.normalize_phone(value, services.company_region(self.company))
            except ValueError as exc:
                raise forms.ValidationError(_("This mobile number is not valid.")) from exc
        elif channel == "email":
            value = value.lower()
        if (
            ContactIdentity.objects.for_company(self.company)
            .filter(channel_type=channel, external_id=value)
            .exists()
        ):
            raise forms.ValidationError(_("Another contact already has this ID on this channel."))
        return value


# --- Accounts -------------------------------------------------------------------------------------
class AccountForm(CustomFieldsMixin, TenantModelForm):
    custom_entity = CustomField.Entity.ACCOUNT
    # "example.com" becomes https://example.com (Django 6 default; said here to keep it stable).
    website = forms.URLField(label=_("Website"), required=False, max_length=200, assume_scheme="https")

    class Meta:
        model = Account
        fields = ["name", "industry", "website", "phone", "email", "address", "owner"]
        labels = {
            "name": _("Name"),
            "industry": _("Industry"),
            "website": _("Website"),
            "phone": _("Phone"),
            "email": _("Email"),
            "address": _("Address"),
            "owner": _("Owner"),
        }
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["owner"].queryset = _people(self.company)
        self.fields["owner"].empty_label = _("Nobody")
        self.add_custom_fields(self.company, self.instance.custom_fields or {})

    def save(self, commit=True):
        account = super().save(commit=False)
        account.custom_fields = self.custom_values(account.custom_fields)
        if commit:
            account.save()
        return account


# --- Tasks ----------------------------------------------------------------------------------------
class TaskForm(TenantModelForm):
    contact = forms.ModelChoiceField(
        label=_("Contact"),
        queryset=Contact.objects.none(),
        required=False,
        to_field_name="public_id",
        empty_label=_("No contact"),
        widget=AjaxModelSelect(reverse_lazy("app:contact_lookup")),
    )

    class Meta:
        model = Task
        fields = ["title", "description", "assigned_to", "due_at", "remind_at", "priority", "contact"]
        labels = {
            "title": _("Task"),
            "description": _("Details"),
            "assigned_to": _("Who does it"),
            "due_at": _("Due"),
            "remind_at": _("Remind them at"),
            "priority": _("Priority"),
        }
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "due_at": forms.DateTimeInput(attrs=DATETIME_WIDGET, format="%Y-%m-%dT%H:%M"),
            "remind_at": forms.DateTimeInput(attrs=DATETIME_WIDGET, format="%Y-%m-%dT%H:%M"),
        }
        help_texts = {"remind_at": _("They get a notification (and an email if they want one) at this time.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["contact"].queryset = Contact.objects.for_company(self.company).alive()
        self.fields["contact"].label_from_instance = lambda c: (
            f"{c.full_name} · {c.mobile or c.email}".rstrip(" ·")
        )
        self.fields["assigned_to"].queryset = User.objects.filter(
            company=self.company, status=User.Status.ACTIVE
        ).order_by("full_name")
        self.fields["assigned_to"].empty_label = _("Nobody yet")
        if self.instance.contact_id:
            self.initial["contact"] = self.instance.contact

    def clean(self):
        cleaned = super().clean()
        remind, due = cleaned.get("remind_at"), cleaned.get("due_at")
        if remind and due and remind > due:
            self.add_error("remind_at", _("The reminder must be before the due time."))
        if remind and remind < timezone.now() - dt.timedelta(minutes=1) and "remind_at" in self.changed_data:
            self.add_error("remind_at", _("The reminder time has already passed."))
        return cleaned

    def task_data(self) -> dict:
        return {f: self.cleaned_data.get(f) for f in self.Meta.fields} | {
            "description": self.cleaned_data.get("description") or ""
        }


# --- Timeline -------------------------------------------------------------------------------------
class ActivityForm(forms.Form):
    KINDS = [
        (Activity.Kind.NOTE, _("Note")),
        (Activity.Kind.CALL, _("Call")),
        (Activity.Kind.MEETING, _("Meeting")),
    ]

    kind = forms.ChoiceField(choices=KINDS, initial=Activity.Kind.NOTE, widget=forms.RadioSelect)
    body = forms.CharField(
        label=_("What happened"), max_length=5000, widget=forms.Textarea(attrs={"rows": 3})
    )
    happened_at = forms.DateTimeField(
        label=_("When"),
        required=False,
        widget=forms.DateTimeInput(attrs=DATETIME_WIDGET, format="%Y-%m-%dT%H:%M"),
    )
    direction = forms.ChoiceField(
        label=_("Call"),
        required=False,
        choices=[("out", _("We called them")), ("in", _("They called us"))],
        initial="out",
    )
    minutes = forms.IntegerField(label=_("Minutes"), required=False, min_value=0, max_value=600)

    def clean_happened_at(self):
        value = self.cleaned_data.get("happened_at") or timezone.now()
        if value > timezone.now() + dt.timedelta(minutes=5):
            raise forms.ValidationError(_("This cannot be in the future."))
        return value


# --- Settings: tags and custom fields -------------------------------------------------------------
class TagForm(TenantModelForm):
    color = forms.ChoiceField(label=_("Color"), choices=[(c, c.title()) for c in Tag.COLORS])

    class Meta:
        model = Tag
        fields = ["name", "color"]
        labels = {"name": _("Name")}

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if (
            Tag.objects.for_company(self.company)
            .filter(name__iexact=name)
            .exclude(pk=self.instance.pk)
            .exists()
        ):
            raise forms.ValidationError(_("A tag with this name already exists."))
        return name


class CustomFieldForm(TenantModelForm):
    choices_text = forms.CharField(
        label=_("Choices"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
        help_text=_("One per line. Only for “One of a list”."),
    )

    class Meta:
        model = CustomField
        fields = ["entity", "label", "key", "field_type", "is_required", "sort_order"]
        labels = {
            "entity": _("For"),
            "label": _("Name"),
            "key": _("Key"),
            "field_type": _("Type"),
            "is_required": _("Must be filled in"),
            "sort_order": _("Order"),
        }
        help_texts = {
            "key": _("Used in imports and the API. Empty = made from the name. Cannot be changed later.")
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["key"].required = False
        self.fields["choices_text"].initial = "\n".join(self.instance.choices or [])
        if self.instance.pk:
            self.fields["key"].disabled = True
            self.fields["entity"].disabled = True
            self.fields["field_type"].disabled = True

    def clean_key(self):
        if self.instance.pk:
            return self.instance.key
        key = slugify(self.cleaned_data.get("key") or self.data.get("label") or "").replace("-", "_")[:50]
        if not key:
            raise forms.ValidationError(_("Give a name or a key."))
        entity = self.data.get("entity") or CustomField.Entity.CONTACT
        if CustomField.objects.for_company(self.company).filter(entity=entity, key=key).exists():
            raise forms.ValidationError(_("Another field already uses this key."))
        return key

    def clean(self):
        cleaned = super().clean()
        choices = [line.strip() for line in (cleaned.get("choices_text") or "").splitlines() if line.strip()]
        kind = cleaned.get("field_type") or self.instance.field_type
        if kind == CustomField.Type.CHOICE and not choices:
            self.add_error("choices_text", _("Give at least one choice."))
        cleaned["choices"] = list(dict.fromkeys(choices))[:100] if kind == CustomField.Type.CHOICE else []
        return cleaned

    def save(self, commit=True):
        field = super().save(commit=False)
        field.choices = self.cleaned_data["choices"]
        if commit:
            field.save()
        return field


# --- Imports --------------------------------------------------------------------------------------
class ImportUploadForm(forms.Form):
    file = forms.FileField(
        label=_("File"),
        help_text=_("CSV or Excel (.xlsx), up to 20 MB. The first row must hold the column names."),
        widget=forms.ClearableFileInput(attrs={"accept": ".csv,.txt,.xlsx"}),
    )


class ImportMappingForm(forms.Form):
    duplicate_rule = forms.ChoiceField(
        label=_("When the mobile number or email is already in your contacts"),
        choices=ContactImport.Duplicates.choices,
        widget=forms.RadioSelect,
    )
    tags = forms.ModelMultipleChoiceField(
        label=_("Add these tags to every imported contact"),
        queryset=Tag.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"data-placeholder": _("No tags")}),
    )
    owner = forms.ModelChoiceField(
        label=_("Owner (when the file has none)"),
        queryset=User.objects.none(),
        required=False,
        empty_label=_("Nobody"),
    )
    stage = forms.ChoiceField(label=_("Stage (when the file has none)"), choices=Contact.Stage.choices)

    def __init__(self, *args, record: ContactImport, choices, **kwargs):
        self.record = record
        initial = kwargs.setdefault("initial", {})
        initial.setdefault("duplicate_rule", record.duplicate_rule)
        initial.setdefault("stage", Contact.Stage.LEAD)
        super().__init__(*args, **kwargs)
        company = record.company
        self.fields["tags"].queryset = Tag.objects.for_company(company)
        self.fields["owner"].queryset = _people(company)
        for index, header in enumerate(record.headers):
            self.fields[f"col_{index}"] = forms.ChoiceField(
                label=header or f"#{index + 1}",
                choices=choices,
                required=False,
                initial=(record.mapping or {}).get(str(index), ""),
                widget=forms.Select(attrs={"class": "form-select-sm"}),
            )

    def columns(self):
        samples = list(zip(*self.record.preview, strict=False)) if self.record.preview else []
        rows = []
        for index, _header in enumerate(self.record.headers):
            sample = [v for v in (samples[index] if index < len(samples) else []) if v][:3]
            rows.append({"field": self[f"col_{index}"], "sample": sample})
        return rows

    def clean(self):
        cleaned = super().clean()
        mapping, seen = {}, set()
        for index in range(len(self.record.headers)):
            target = cleaned.get(f"col_{index}")
            if not target:
                continue
            if target in seen and target != "tags":
                self.add_error(f"col_{index}", _("Another column already goes here."))
                continue
            seen.add(target)
            mapping[str(index)] = target
        if not seen & {"full_name", "first_name", "last_name", "mobile", "email"}:
            raise forms.ValidationError(
                _("Choose at least the column with the name, the mobile number or the email.")
            )
        cleaned["mapping"] = mapping
        return cleaned


class SegmentForm(forms.Form):
    name = forms.CharField(label=_("Name of the view"), max_length=100)
    is_shared = forms.BooleanField(
        label=_("Everyone in the company can use it"), required=False, initial=True
    )


# Saved with a segment / view: the filters of the contact list.
SEGMENT_FILTER_KEYS = ("q", "stage", "owner", "tag", "account", "source", "created_from", "created_to")


def clean_segment_filters(data) -> dict:
    return {k: str(data.get(k))[:100] for k in SEGMENT_FILTER_KEYS if data.get(k)}
