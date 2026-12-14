"""Phase 12 hardening: Content-Security-Policy, file types from content, limits on public endpoints,
the real client address behind Nginx, private files sent by Nginx."""

import json
import re
from pathlib import Path

import pytest
from django.conf import settings as django_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse

from apps.channels import services as channel_services
from apps.channels.adapters.base import SendResult
from apps.channels.adapters.telegram import TelegramAdapter
from apps.core import csp, filetypes, ratelimit
from apps.core.files import private_file_response
from apps.core.utils import get_client_ip, get_scope_ip
from apps.inbox.models import Attachment

from .conftest import logged_in
from .test_inbox import customer_writes

pytestmark = pytest.mark.django_db

TEMPLATES = Path(django_settings.BASE_DIR) / "templates"
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


# --- Content-Security-Policy ------------------------------------------------------------------------
def test_templates_have_no_inline_handlers_and_every_inline_script_has_the_nonce():
    handler = re.compile(r"<[^>]*\son[a-z]+\s*=", re.IGNORECASE)
    script = re.compile(r"<script\b([^>]*)>", re.IGNORECASE)
    problems = []
    for path in TEMPLATES.rglob("*.html"):
        if "emails" in path.parts:
            continue  # emails are not web pages
        text = path.read_text(encoding="utf-8")
        name = path.relative_to(TEMPLATES)
        if handler.search(text):
            problems.append(f"{name}: inline on…= handler")
        if "javascript:" in text:
            problems.append(f"{name}: javascript: link")
        for attrs in script.findall(text):
            if "src=" in attrs or "application/json" in attrs or "application/ld+json" in attrs:
                continue
            if 'nonce="{{ csp_nonce }}"' not in attrs:
                problems.append(f"{name}: <script{attrs}> without the nonce")
    assert problems == []


def test_every_page_gets_the_policy_with_its_own_nonce(client):
    first = client.get(reverse("accounts:login"))
    second = client.get(reverse("accounts:login"))
    header = first["Content-Security-Policy"]
    nonce = re.search(r"'nonce-([^']+)'", header).group(1)
    assert f'nonce="{nonce}"' in first.content.decode()  # the theme script in the layout
    assert nonce not in second["Content-Security-Policy"]
    for part in ("default-src 'self'", "frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'"):
        assert part in header
    assert "report-uri /csp-report/" in header
    assert (
        "https://tokenized.sandbox.bka.sh" in header and "https://*.sslcommerz.com" in header
    )  # form-action
    assert "camera=()" in first["Permissions-Policy"]


def test_report_only_mode_and_switching_it_off(client, settings):
    settings.CSP_REPORT_ONLY = True
    response = client.get(reverse("accounts:login"))
    assert "Content-Security-Policy" not in response
    assert "default-src 'self'" in response["Content-Security-Policy-Report-Only"]
    settings.CSP_ENABLED = False
    response = client.get(reverse("accounts:login"))
    assert "Content-Security-Policy" not in response and "Content-Security-Policy-Report-Only" not in response


def test_json_answers_get_no_policy(client):
    response = client.get(reverse("health"))
    assert "Content-Security-Policy" not in response


def test_csp_reports_are_logged_kept_and_limited(client, caplog):
    body = {
        "csp-report": {
            "document-uri": "https://crm.test/app/inbox/?q=secret",
            "violated-directive": "script-src-elem",
            "blocked-uri": "inline",
            "source-file": "https://crm.test/app/inbox/",
            "line-number": 12,
        }
    }
    url = reverse("public:csp_report")
    with caplog.at_level("WARNING", logger="apps.security.csp"):
        response = client.post(url, json.dumps(body), content_type="application/csp-report")
    assert response.status_code == 204
    assert "CSP blocked script-src-elem inline on /app/inbox/" in caplog.text
    assert csp.recent()[0]["page"] == "/app/inbox/"  # the query (which may hold data) is dropped
    assert client.post(url, "not json", content_type="application/csp-report").status_code == 204
    for _ in range(25):
        client.post(url, json.dumps(body), content_type="application/csp-report")
    assert len(csp.recent()) == 19  # 20 a minute per address (one was the broken one), the rest ignored


# --- File types --------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("head", "name", "expected"),
    [
        (PNG, "x.txt", "image/png"),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "photo", "image/jpeg"),
        (b"GIF89a\x01\x00", "", "image/gif"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 ", "a.webp", "image/webp"),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", "", "audio/wav"),
        (b"%PDF-1.7\n", "invoice.exe", "application/pdf"),
        (
            b"PK\x03\x04\x14\x00",
            "report.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        (
            b"PK\x03\x04\x14\x00",
            "sheet.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        (b"PK\x03\x04\x14\x00", "files.zip", "application/zip"),
        (b"PK\x03\x04\x14\x00", "app.apk", "application/vnd.android.package-archive"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1\x00", "old.doc", "application/msword"),
        (b"\x00\x00\x00\x18ftypmp42", "clip.mov", "video/mp4"),
        (b"\x00\x00\x00\x18ftypM4A ", "", "audio/mp4"),
        (b"OggS\x00\x02", "voice", "audio/ogg"),
        (b"ID3\x04\x00", "", "audio/mpeg"),
        (b"MZ\x90\x00\x03\x00\x00\x00", "photo.jpg", "application/x-msdownload"),
        (b"MZ is my initials, hello", "note.txt", "text/plain"),
        (b"\x7fELF\x02\x01", "", "application/x-executable"),
        (b"<!DOCTYPE html><html>", "cat.png", "text/html"),
        (b"  <svg xmlns='http://www.w3.org/2000/svg'>", "logo.png", "image/svg+xml"),
        (b"<?xml version='1.0'?><svg>", "", "image/svg+xml"),
        ("name,mobile\nরহিম,017".encode(), "contacts.csv", "text/csv"),
        ("সাধারণ লেখা".encode(), "note", "text/plain"),
        (b"\x00\x01\x02\x03binary", "x.png", "application/octet-stream"),
        (b"", "empty.txt", "application/octet-stream"),
    ],
)
def test_file_types_come_from_the_bytes(head, name, expected):
    assert filetypes.detect(head, name) == expected


def test_a_text_cut_in_the_middle_of_a_letter_is_still_text():
    text = ("ক" * 2000).encode()[: filetypes.HEAD_BYTES - 1]  # the sample ends inside a character
    assert filetypes.detect(text, "") == "text/plain"


@pytest.fixture
def telegram(company, owner, plan):
    plan.features = {"telegram": True}
    plan.max_channels = 5
    plan.save()
    return channel_services.create_channel(
        company,
        channel_type="telegram",
        name="Bot",
        credentials={"bot_token": "1:A"},
        settings={},
        external_id="555",
        by=owner,
    )


def test_agents_cannot_send_disguised_files_and_real_types_are_kept(
    owner, telegram, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(TelegramAdapter, "send", lambda self, message: SendResult(provider_message_id="1"))
    conversation = customer_writes(telegram).conversation
    client = logged_in(owner)
    url = reverse("app:inbox_send", args=[conversation.public_id])
    page = SimpleUploadedFile("cat.png", b"<html><script>alert(1)</script>", content_type="image/png")
    refused = client.post(url, {"body": "", "files": [page], "client_id": "a"})
    assert refused.status_code == 400 and "cannot be sent" in refused.json()["error"]
    program = SimpleUploadedFile("report.pdf", b"MZ\x90\x00\x03\x00\x00\x00", content_type="application/pdf")
    assert client.post(url, {"files": [program], "client_id": "b"}).status_code == 400
    picture = SimpleUploadedFile("notes.txt", PNG, content_type="text/plain")
    with django_capture_on_commit_callbacks(execute=True):
        sent = client.post(url, {"files": [picture], "client_id": "c"})
    assert sent.status_code == 200
    attachment = Attachment.objects.get()
    assert attachment.mime_type == "image/png" and attachment.message.kind == "image"


def test_provider_labels_are_not_trusted(owner, telegram):
    from apps.channels.adapters.base import InboundAttachment, InboundMessage
    from apps.inbox import services as inbox

    message = inbox.receive(
        telegram,
        InboundMessage(
            identity_type="telegram",
            external_user_id="77",
            name="Rina",
            provider_message_id="m-1",
            body="",
            kind="image",
            attachments=[
                InboundAttachment(
                    kind="image", mime_type="image/jpeg", name="x.jpg", content=b"<html>hi</html>"
                )
            ],
        ),
    )
    assert message.attachments.get().mime_type == "text/html"  # offered only as a download


# --- Limits on public endpoints ---------------------------------------------------------------------
def test_an_address_sending_bad_webhooks_is_stopped_for_a_minute(client, settings):
    settings.META_APP_SECRET = "app-secret"
    url = reverse("webhooks:meta")
    for _ in range(30):
        response = client.post(
            url, b"{}", content_type="application/json", HTTP_X_HUB_SIGNATURE_256="sha256=bad"
        )
        assert response.status_code == 403
    stopped = client.post(url, b"{}", content_type="application/json", HTTP_X_HUB_SIGNATURE_256="sha256=bad")
    assert stopped.status_code == 429 and stopped["Retry-After"] == "60"
    other = client.post(
        url,
        b"{}",
        content_type="application/json",
        HTTP_X_HUB_SIGNATURE_256="sha256=bad",
        REMOTE_ADDR="10.9.9.9",
    )
    assert other.status_code == 403  # another address is not affected


def test_guessing_unsubscribe_and_rating_links_is_limited(client):
    for _ in range(30):
        assert client.get("/u/not-a-code/").status_code == 404
    assert client.get("/u/not-a-code/").status_code == 429
    for _ in range(30):
        assert client.get("/r/nope/").status_code == 404
    assert client.get("/r/nope/").status_code == 429


def test_ratelimit_counts_per_window():
    assert ratelimit.take("t", "a", limit=2, window=60)
    assert ratelimit.take("t", "a", limit=2, window=60)
    assert not ratelimit.take("t", "a", limit=2, window=60)
    assert ratelimit.take("t", "b", limit=2, window=60)


# --- The real client address behind Nginx -----------------------------------------------------------
def test_client_address_behind_the_proxy(settings):
    request = RequestFactory().get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_FORWARDED_FOR="1.2.3.4, 203.0.113.9")
    settings.PROXY_COUNT = 0
    assert get_client_ip(request) == "127.0.0.1"
    settings.PROXY_COUNT = 1
    assert get_client_ip(request) == "203.0.113.9"  # the address Nginx saw, not one the client wrote
    scope = {"client": ("127.0.0.1", 5000), "headers": [(b"x-forwarded-for", b"1.2.3.4, 203.0.113.9")]}
    assert get_scope_ip(scope) == "203.0.113.9"
    settings.PROXY_COUNT = 0
    assert get_scope_ip(scope) == "127.0.0.1"


def test_api_wrong_key_lock_is_per_real_address(client, settings):
    settings.PROXY_COUNT = 1
    url = "/api/v1/"
    for _ in range(20):
        client.get(url, HTTP_AUTHORIZATION="Bearer ock_wrong_key", HTTP_X_FORWARDED_FOR="198.51.100.1")
    assert (
        client.get(url, HTTP_AUTHORIZATION="Bearer x", HTTP_X_FORWARDED_FOR="198.51.100.1").status_code == 429
    )
    # Another customer behind the same Nginx is not locked out.
    assert (
        client.get(url, HTTP_AUTHORIZATION="Bearer x", HTTP_X_FORWARDED_FOR="198.51.100.2").status_code == 401
    )


# --- Private files ----------------------------------------------------------------------------------
class _File:
    name = "attachments/7/2026/12/report v2.pdf"

    def __bool__(self):
        return True


def test_nginx_sends_private_files_when_configured(settings):
    settings.PRIVATE_MEDIA_ACCEL_PREFIX = "/_private/"
    response = private_file_response(_File(), filename="Report v2.pdf", content_type="application/pdf")
    assert response["X-Accel-Redirect"] == "/_private/attachments/7/2026/12/report%20v2.pdf"
    assert response["Content-Disposition"] == 'attachment; filename="Report v2.pdf"'
    assert response["X-Content-Type-Options"] == "nosniff" and response.content == b""


def test_provider_calls_share_one_certificate_store_that_checks_certificates():
    """Building the store per call cost up to half a second (Phase 12 load test); sharing it must
    not loosen anything."""
    import ssl

    from apps.channels import http

    context = http.tls_context()
    assert context is http.tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
