import json

import pytest
from django.test import Client
from django.urls import reverse

from apps.core import theme

from .conftest import logged_in

# --- choices, cleaning and the user > company > platform order --------------------------------


def test_clean_keeps_valid_choices_and_drops_blanks():
    assert theme.clean({"mode": "Dark", "color": "#7C3AED", "sidebar": "", "radius": "1.5", "x": "y"}) == {
        "mode": "dark",
        "color": "#7c3aed",
        "radius": "1.5",
    }


@pytest.mark.parametrize(
    "data",
    [
        {"mode": "neon"},
        {"color": "#12345"},
        {"color": "red; background: url(x)"},
        {"sidebar": "transparent"},
        {"radius": "9"},
        ["mode", "dark"],
    ],
)
def test_clean_rejects_values_that_are_not_allowed(data):
    with pytest.raises(theme.InvalidTheme):
        theme.clean(data)


def test_bad_stored_value_never_breaks_a_page():
    assert theme.stored({"color": "javascript:alert(1)"}) == {}
    assert theme.stored(None) == {}


def test_user_choice_beats_company_default_beats_platform_default(settings):
    settings.THEME_DEFAULTS = {"mode": "light", "color": "teal", "sidebar": "bogus"}
    resolved = theme.resolve({"color": "pink"}, {"color": "green", "radius": "0"})
    assert resolved == {"mode": "light", "color": "pink", "sidebar": "dark", "radius": "0"}


def test_template_values_for_preset_and_custom_colors():
    preset = theme.for_template({"mode": "auto", "color": "teal", "sidebar": "light", "radius": "1"})
    assert (preset["preset_color"], preset["custom_color"], preset["dark_sidebar"]) == ("teal", "", False)
    custom = theme.for_template({"mode": "auto", "color": "#7c3aed", "sidebar": "brand", "radius": "1"})
    assert (custom["preset_color"], custom["custom_color"], custom["dark_sidebar"]) == ("", "#7c3aed", True)


# --- saving a user's own choices ----------------------------------------------------------------


def post_json(client, url, data):
    return client.post(url, json.dumps(data), content_type="application/json")


def test_user_saves_own_appearance_and_other_tabs_are_told(agent, monkeypatch):
    pushed = []
    monkeypatch.setattr("apps.accounts.services.push_to_user", lambda *a: pushed.append(a))
    client = logged_in(agent)

    choice = {"color": "#0EA5E9", "mode": "dark", "origin": "t1"}
    response = post_json(client, reverse("accounts:appearance"), choice)

    saved = {"mode": "dark", "color": "#0ea5e9"}
    assert response.status_code == 200
    assert response.json() == {"appearance": saved}
    agent.refresh_from_db()
    assert agent.appearance == saved
    assert pushed == [(agent.pk, "ui.theme", {"appearance": saved, "origin": "t1"})]


def test_invalid_appearance_is_refused_and_nothing_changes(agent):
    client = logged_in(agent)
    url = reverse("accounts:appearance")
    assert post_json(client, url, {"color": "url(evil)"}).status_code == 400
    assert client.post(url, "not json", content_type="application/json").status_code == 400
    assert client.get(url).status_code == 405
    agent.refresh_from_db()
    assert agent.appearance == {}


def test_appearance_needs_login(db):
    response = Client().post(reverse("accounts:appearance"), "{}", content_type="application/json")
    assert response.status_code == 302


# --- the company default ------------------------------------------------------------------------


def test_owner_sets_company_default_and_colleagues_are_told(owner, company, monkeypatch):
    pushed = []
    monkeypatch.setattr("apps.companies.views.push_to_company", lambda *a: pushed.append(a))

    choice = {"color": "green", "sidebar": "brand"}
    response = post_json(logged_in(owner), reverse("app:company_appearance"), choice)

    assert response.status_code == 200
    company.settings.refresh_from_db()
    assert company.settings.appearance == choice
    assert pushed == [(company.pk, "ui.company_theme", {"appearance": choice, "origin": ""})]


def test_agent_cannot_set_company_default(agent, company):
    response = post_json(logged_in(agent), reverse("app:company_appearance"), {"color": "red"})
    assert response.status_code == 403
    company.settings.refresh_from_db()
    assert company.settings.appearance == {}


# --- what the pages render ----------------------------------------------------------------------


def test_page_uses_company_default_until_user_picks_own(agent, company):
    company.settings.appearance = {"color": "green", "sidebar": "light"}
    company.settings.save()

    html = logged_in(agent).get(reverse("app:dashboard")).content.decode()
    assert 'data-bs-theme-primary="green"' in html
    assert 'data-sidebar="light"' in html
    assert 'id="appearance-panel"' in html
    assert '"companyUrl": ""' in html  # an agent may not change the company default

    agent.appearance = {"color": "#7c3aed", "mode": "dark"}
    agent.save()
    html = logged_in(agent).get(reverse("app:dashboard")).content.decode()
    assert 'style="--tblr-primary: #7c3aed"' in html
    assert "data-bs-theme-primary=" not in html
    assert 'data-bs-theme="dark"' in html


def test_owner_sees_company_default_button(owner):
    html = logged_in(owner).get(reverse("app:dashboard")).content.decode()
    assert reverse("app:company_appearance") in html


def test_login_page_has_mode_toggle(db):
    html = Client().get(reverse("accounts:login")).content.decode()
    assert "data-theme-toggle" in html
    assert "data-theme-guest" in html
