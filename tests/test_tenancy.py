import pytest
from django import forms
from django.http import Http404

from apps.core.forms import TenantModelForm
from apps.core.shortcuts import get_for_company_or_404
from apps.rbac.models import Team


class TeamForm(TenantModelForm):
    class Meta:
        model = Team
        fields = ["name", "lead", "members"]


def test_for_company_none_raises(db):
    with pytest.raises(ValueError):
        Team.objects.for_company(None)


def test_for_company_returns_only_that_company(company, other_company):
    Team.objects.create(company=other_company, name="Sales")
    names_a = set(Team.objects.for_company(company).values_list("name", flat=True))
    names_b = set(Team.objects.for_company(other_company).values_list("name", flat=True))
    assert names_a == {"Support"}
    assert names_b == {"Support", "Sales"}
    assert Team.objects.for_company(company.pk).count() == 1


def test_form_dropdowns_only_show_own_company(company, other_company, agent, make_user, root_user):
    stranger = make_user(other_company, "agent")
    form = TeamForm(company=company)
    leads = set(form.fields["lead"].queryset)
    members = set(form.fields["members"].queryset)
    assert agent in leads and agent in members
    assert stranger not in leads and stranger not in members
    assert root_user not in leads


def test_form_rejects_user_of_other_company(company, other_company, make_user):
    stranger = make_user(other_company, "agent")
    form = TeamForm({"name": "Night shift", "lead": stranger.pk}, company=company)
    assert not form.is_valid()
    assert "lead" in form.errors


def test_form_sets_company_on_new_rows(company, agent):
    form = TeamForm({"name": "Night shift", "lead": agent.pk, "members": [agent.pk]}, company=company)
    assert form.is_valid(), form.errors
    team = form.save()
    assert team.company == company
    assert list(team.members.all()) == [agent]


def test_form_needs_company():
    with pytest.raises(TypeError):
        TeamForm()
    with pytest.raises(ValueError):
        TeamForm(company=None)


def test_form_refuses_row_of_other_company(company, other_company):
    team_b = Team.objects.for_company(other_company).get()
    form = TeamForm({"name": "Renamed"}, instance=team_b, company=company)
    assert form.is_valid()
    with pytest.raises(ValueError):
        form.save()


def test_get_for_company_or_404(company, other_company):
    team_b = Team.objects.for_company(other_company).get()
    with pytest.raises(Http404):
        get_for_company_or_404(Team, company, public_id=team_b.public_id)
    assert get_for_company_or_404(Team, other_company, public_id=team_b.public_id) == team_b
    with pytest.raises(Http404):
        get_for_company_or_404(Team.objects.all(), company, public_id=team_b.public_id)


def test_tenant_form_is_a_model_form():
    assert issubclass(TenantModelForm, forms.ModelForm)
