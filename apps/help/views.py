"""Help: the user guides of docs/guides/<language>/<guide>.md, shown inside the app.

Each person sees the guides for what they do: agents the agent guide, people who manage company
settings also the admin guide, root staff the root guide. Bangla falls back to English for a guide
not translated yet. The Markdown is turned into HTML and cleaned with nh3 (only plain formatting
survives), and kept in memory until the file changes.
"""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import markdown
import nh3
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _

GUIDES_DIR = Path(settings.BASE_DIR) / "docs" / "guides"


@dataclass(frozen=True)
class Guide:
    slug: str
    title: str
    summary: str
    icon: str


GUIDES = [
    Guide(
        "agent",
        _("Guide for agents"),
        _("The inbox, contacts, deals, tickets and tasks: your day here."),
        "ti-headset",
    ),
    Guide(
        "admin",
        _("Guide for company admins"),
        _("Users, roles, channels, automation, billing and your data."),
        "ti-building",
    ),
    Guide(
        "channels",
        _("Connecting channels"),
        _("The rules and steps for website chat, email, SMS, WhatsApp, Messenger, Instagram and Telegram."),
        "ti-plug-connected",
    ),
    Guide(
        "root",
        _("Guide for the platform team"),
        _("Companies, plans, billing, the System page and the pilot."),
        "ti-shield-lock",
    ),
]

ALLOWED_TAGS = {
    "h1", "h2", "h3", "h4", "p", "ul", "ol", "li", "a", "strong", "em", "code", "pre", "blockquote",
    "hr", "br", "table", "thead", "tbody", "tr", "th", "td", "kbd", "div", "span",
}  # fmt: skip
ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"},
    "h2": {"id"},
    "h3": {"id"},
    "div": {"class"},
    "th": {"align"},
    "td": {"align"},
}


def guides_for(user) -> list[Guide]:
    """Root staff connect Meta channels for companies, so they get the channels guide too."""
    if user.is_root_user:
        return [g for g in GUIDES if g.slug in ("root", "channels")]
    from apps.company_admin.views import SETTINGS_PERMS

    admin = user.is_owner or any(user.can(code) for code in SETTINGS_PERMS)
    channels = user.is_owner or user.can("settings.channels")
    allowed = {"agent"} | ({"admin"} if admin else set()) | ({"channels"} if channels else set())
    return [g for g in GUIDES if g.slug in allowed]


def _file(slug: str, language: str) -> Path:
    for code in (language, "en"):
        path = GUIDES_DIR / code / f"{slug}.md"
        if path.exists():
            return path
    raise Http404


@lru_cache(maxsize=32)
def _render(path: str, mtime: float) -> tuple[str, str]:
    md = markdown.Markdown(
        extensions=["toc", "tables", "fenced_code", "sane_lists"],
        extension_configs={"toc": {"toc_depth": "2-2"}},
        tab_length=2,  # nested lists indented by 2 (or 3 under "1."), as GitHub shows the same files
    )
    html = md.convert(Path(path).read_text(encoding="utf-8"))
    clean = nh3.clean(
        html, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, url_schemes={"http", "https", "mailto"}
    )
    toc = nh3.clean(md.toc, tags={"div", "ul", "li", "a"}, attributes={"a": {"href"}, "div": {"class"}})
    return clean, toc


def _layout(user) -> str:
    return "layouts/root.html" if user.is_root_user else "layouts/app.html"


@login_required
def index(request):
    guides = guides_for(request.user)
    company = getattr(request, "company", None)
    show_api = bool(company and company.has_feature("api") and request.user.can("settings.api"))
    return render(
        request, "help/index.html", {"guides": guides, "layout": _layout(request.user), "show_api": show_api}
    )


@login_required
def guide(request, guide):
    found = next((g for g in guides_for(request.user) if g.slug == guide), None)
    if found is None:
        raise Http404
    path = _file(found.slug, (get_language() or "en").split("-")[0])
    html, toc = _render(str(path), path.stat().st_mtime)
    return render(
        request,
        "help/guide.html",
        {
            "guide": found,
            "html": html,
            "toc": toc,
            "layout": _layout(request.user),
            "guides": guides_for(request.user),
        },
    )
