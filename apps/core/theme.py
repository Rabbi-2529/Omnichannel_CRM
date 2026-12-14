"""Look and feel: light/dark mode, accent color, sidebar style and corner shape.

Every user can change each choice. A choice the user has not made follows the company's default,
then the platform default (settings.THEME_DEFAULTS). Accent colors are Tabler palette names
(rendered as data-bs-theme-primary) or any "#rrggbb" color (rendered as --tblr-primary).
"""

import re

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.utils.translation import gettext_lazy as _

KEYS = ("mode", "color", "sidebar", "radius")

MODES = {"auto": _("System"), "light": _("Light"), "dark": _("Dark")}
MODE_ICONS = {"auto": "ti-device-desktop", "light": "ti-sun", "dark": "ti-moon"}
COLORS = {
    "blue": _("Blue"),
    "azure": _("Azure"),
    "indigo": _("Indigo"),
    "purple": _("Purple"),
    "pink": _("Pink"),
    "red": _("Red"),
    "orange": _("Orange"),
    "yellow": _("Yellow"),
    "lime": _("Lime"),
    "green": _("Green"),
    "teal": _("Teal"),
    "cyan": _("Cyan"),
}
SIDEBARS = {"dark": _("Dark"), "light": _("Light"), "brand": _("Colored")}
RADII = {"0": _("Sharp"), "1": _("Normal"), "1.5": _("Round")}

BUILT_IN_DEFAULTS = {"mode": "auto", "color": "blue", "sidebar": "dark", "radius": "1"}
HEX_COLOR = re.compile(r"^#[0-9a-f]{6}$")


class InvalidTheme(ValueError):
    pass


def _valid(key: str, value: str) -> bool:
    if key == "mode":
        return value in MODES
    if key == "color":
        return value in COLORS or bool(HEX_COLOR.match(value))
    if key == "sidebar":
        return value in SIDEBARS
    if key == "radius":
        return value in RADII
    return False


def clean(data) -> dict:
    """The valid choices in `data`. Empty values are left out (= follow the default).
    Raises InvalidTheme for a value that is not allowed; unknown keys are ignored."""
    if not isinstance(data, dict):
        raise InvalidTheme("appearance must be an object")
    cleaned = {}
    for key in KEYS:
        value = str(data.get(key) or "").strip().lower()
        if not value:
            continue
        if not _valid(key, value):
            raise InvalidTheme(f"{key}: {value!r} is not allowed")
        cleaned[key] = value
    return cleaned


def defaults() -> dict:
    """Platform defaults: settings.THEME_DEFAULTS where valid, else the built-in ones."""
    configured = getattr(settings, "THEME_DEFAULTS", {})
    result = {}
    for key in KEYS:
        value = str(configured.get(key) or "").strip().lower()
        result[key] = value if _valid(key, value) else BUILT_IN_DEFAULTS[key]
    return result


def stored(value) -> dict:
    """Valid choices of a saved appearance (bad saved values are dropped)."""
    try:
        return clean(value or {})
    except InvalidTheme:
        return {}  # never let a bad stored value break every page


def company_appearance(company) -> dict:
    if company is None:
        return {}
    try:
        return stored(company.settings.appearance)
    except ObjectDoesNotExist:
        return {}


def resolve(user_choices: dict, company_choices: dict) -> dict:
    """The theme a page uses: user choice, else company default, else platform default."""
    return {**defaults(), **stored(company_choices), **stored(user_choices)}


def for_template(theme: dict) -> dict:
    """What layouts/base.html needs to render the <html> attributes."""
    custom = bool(HEX_COLOR.match(theme["color"]))
    return {
        **theme,
        "custom_color": theme["color"] if custom else "",
        "preset_color": "" if custom else theme["color"],
        "dark_sidebar": theme["sidebar"] != "light",
    }


def choices() -> dict:
    """Options for the appearance panel, with translated labels."""
    return {
        "modes": [(key, label, MODE_ICONS[key]) for key, label in MODES.items()],
        "colors": list(COLORS.items()),
        "sidebars": list(SIDEBARS.items()),
        "radii": list(RADII.items()),
    }
