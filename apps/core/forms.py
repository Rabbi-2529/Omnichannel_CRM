from django import forms
from django.core.exceptions import FieldDoesNotExist

from .models import TenantModel


def _has_company_field(model) -> bool:
    try:
        model._meta.get_field("company")
    except FieldDoesNotExist:
        return False
    return True


class TenantModelForm(forms.ModelForm):
    """ModelForm for company data.

    - Needs `company=` and refuses to work without it.
    - Every dropdown (users, teams, roles, tags, ...) is limited to the same company.
      Dropdowns are the most common way data leaks between companies.
    - New rows get `company` set automatically.
    """

    def __init__(self, *args, company, **kwargs):
        if company is None:
            raise ValueError("TenantModelForm needs a company")
        self.company = company
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            queryset = getattr(field, "queryset", None)
            if queryset is not None and _has_company_field(queryset.model):
                field.queryset = queryset.filter(company=company)

    def save(self, commit=True):
        instance = super().save(commit=False)
        if isinstance(instance, TenantModel) and instance.company_id is None:
            instance.company = self.company
        elif isinstance(instance, TenantModel) and instance.company_id != self.company.pk:
            raise ValueError("This row belongs to another company")
        if commit:
            instance.save()
            self.save_m2m()
        return instance
