import pytest
from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured

from apps.core import crypto
from apps.core.emails import render_email
from apps.core.presence import MemoryPresence
from apps.notifications.tasks import presence_sweep


def test_encryption_round_trip():
    field = crypto.EncryptedTextField()
    stored = field.get_prep_value("api-secret-ভালো")
    assert stored != "api-secret-ভালো"
    assert field.from_db_value(stored, None, None) == "api-secret-ভালো"
    assert field.get_prep_value("") == ""


def test_encrypted_json_round_trip():
    field = crypto.EncryptedJSONField()
    value = {"token": "abc", "page_id": 42}
    assert field.from_db_value(field.get_prep_value(value), None, None) == value
    assert field.get_prep_value(None) is None


def test_key_rotation(settings):
    old_key, new_key = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEY = old_key
    token = crypto.encrypt_str("secret")
    settings.FIELD_ENCRYPTION_KEY = f"{new_key},{old_key}"
    assert crypto.decrypt_str(token) == "secret"


def test_missing_key(settings):
    settings.FIELD_ENCRYPTION_KEY = ""
    with pytest.raises(ImproperlyConfigured):
        crypto.encrypt_str("x")


def test_presence_counts_connections(monkeypatch):
    presence = MemoryPresence(ttl=70)
    assert presence.touch("co:1", 7, "tab-a") is True  # came online
    assert presence.touch("co:1", 7, "tab-b") is False  # second tab
    assert presence.online_user_ids("co:1") == {7}
    assert presence.leave("co:1", 7, "tab-a") is False  # still has tab-b
    assert presence.leave("co:1", 7, "tab-b") is True  # now offline
    assert presence.online_user_ids("co:1") == set()


def test_presence_sweep_finds_vanished_users(monkeypatch):
    presence = MemoryPresence(ttl=70)
    now = [1000.0]
    monkeypatch.setattr("apps.core.presence.time.time", lambda: now[0])
    presence.touch("co:1", 7, "tab")
    presence.touch("root", 1, "tab")
    now[0] += 100  # no ping for 100 s
    assert sorted(presence.sweep()) == [("co:1", 7), ("root", 1)]
    assert presence.online_user_ids("co:1") == set()


def test_presence_sweep_task(db):
    assert presence_sweep() == 0


@pytest.mark.parametrize("language", ["en", "bn"])
@pytest.mark.parametrize("template", ["invite", "welcome", "password_reset"])
def test_emails_render(db, template, language):  # the brand name and logo come from the database
    context = {
        "full_name": "Rahim",
        "company_name": "Alpha <Ltd>",
        "invite_url": "http://x/invite/t/",
        "login_url": "http://x/login/",
        "reset_url": "http://x/reset/",
        "hours": 72,
    }
    subject, text, html = render_email(template, context, language)
    assert subject and "\n" not in subject
    assert "Rahim" in text and "Rahim" in html
    if template == "invite":
        assert "Alpha <Ltd>" in text  # plain text is not HTML-escaped
        assert "Alpha &lt;Ltd&gt;" in html


def test_channel_layer_read_timeout_outlasts_blocking_receive():
    """Production channel layer: redis-py's read timeout must be longer than channels-redis' wait."""
    from channels_redis.core import RedisChannelLayer

    from config.settings import base

    hosts = base.CHANNEL_LAYERS["default"]["CONFIG"]["hosts"]
    assert all(h["socket_timeout"] > RedisChannelLayer.brpop_timeout for h in hosts)
