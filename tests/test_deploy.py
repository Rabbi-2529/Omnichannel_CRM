"""The server files in deploy/: mistakes in them only show on a real server, so check what we can."""

import re
from pathlib import Path

import pytest
from django.core.exceptions import DisallowedHost

ROOT = Path(__file__).resolve().parent.parent
NEEDED = {"host", "x-forwarded-for", "x-forwarded-proto"}


def _proxied_locations(conf: str) -> dict[str, set[str]]:
    """Each location that proxies, with the headers nginx really sends from it.

    nginx's rule: proxy_set_header is inherited from the server block only when the location has no
    proxy_set_header of its own.
    """
    conf = re.sub(r"#.*", "", conf)
    server = next(block for block in re.split(r"\bserver\s*\{", conf) if "proxy_pass" in block)
    locations = re.findall(r"location\s+([^{]+?)\s*\{([^{}]*)\}", server)
    outside = re.sub(r"location\s+[^{]+\{[^{}]*\}", "", server)

    def headers(text: str) -> set[str]:
        return {name.lower() for name in re.findall(r"proxy_set_header\s+(\S+)", text)}

    return {path: headers(body) or headers(outside) for path, body in locations if "proxy_pass" in body}


def test_every_proxied_location_sends_the_host_and_the_client():
    found = _proxied_locations((ROOT / "deploy/nginx/crm.conf").read_text(encoding="utf-8"))
    assert set(found) == {"/", "/ws/"}
    for path, headers in found.items():
        assert headers >= NEEDED, f"location {path} does not send {NEEDED - headers}"


def test_the_check_notices_a_location_that_drops_the_inherited_headers():
    conf = """server { proxy_set_header Host $host;
        location / { proxy_pass http://crm_app; proxy_set_header Connection ""; } }"""
    assert _proxied_locations(conf) == {"/": {"connection"}}


def test_django_refuses_the_host_nginx_sends_without_the_header(rf, settings):
    """Why it matters: without our Host header nginx sends the upstream's name, and that is a 400."""
    settings.ALLOWED_HOSTS = ["crm.example.com"]
    assert rf.get("/", headers={"host": "crm.example.com"}).get_host() == "crm.example.com"
    with pytest.raises(DisallowedHost):
        rf.get("/", headers={"host": "crm_app"}).get_host()
