"""Choice lists used by several forms."""

import zoneinfo
from functools import lru_cache

from django.utils.translation import gettext_lazy as _

# Countries the platform is sold in first; a stored code that is not here is still shown.
COUNTRIES = [
    ("BD", _("Bangladesh")),
    ("IN", _("India")),
    ("NP", _("Nepal")),
    ("BT", _("Bhutan")),
    ("PK", _("Pakistan")),
    ("LK", _("Sri Lanka")),
    ("MM", _("Myanmar")),
    ("MY", _("Malaysia")),
    ("SG", _("Singapore")),
    ("AE", _("United Arab Emirates")),
    ("SA", _("Saudi Arabia")),
    ("QA", _("Qatar")),
    ("KW", _("Kuwait")),
    ("OM", _("Oman")),
    ("GB", _("United Kingdom")),
    ("US", _("United States")),
    ("CA", _("Canada")),
    ("AU", _("Australia")),
]


def country_choices(current: str = "") -> list:
    choices = list(COUNTRIES)
    if current and current not in dict(choices):
        choices.append((current, current))
    return choices


@lru_cache(maxsize=1)
def timezone_choices() -> list:
    zones = sorted(z for z in zoneinfo.available_timezones() if "/" in z and not z.startswith("Etc/"))
    first = ["Asia/Dhaka", "Asia/Kolkata", "Asia/Dubai", "Asia/Riyadh", "Asia/Singapore", "UTC"]
    return [(z, z) for z in first] + [(z, z) for z in zones if z not in first]
