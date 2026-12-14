"""Making and checking API keys. The full key is shown once; only its SHA-256 is stored
(the key is 32 random characters, so a fast hash is enough: there is nothing to guess)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import string

PREFIX_CHARS = string.ascii_lowercase + string.digits


def new_key() -> tuple[str, str, str]:
    """(full key, prefix, hash)."""
    prefix = "".join(secrets.choice(PREFIX_CHARS) for _ in range(8))
    key = f"ock_{prefix}_{secrets.token_urlsafe(32)}"
    return key, prefix, digest(key)


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def split(key: str) -> str | None:
    """The prefix of a well-formed key, else None."""
    parts = (key or "").strip().split("_", 2)
    if len(parts) != 3 or parts[0] != "ock" or len(parts[1]) != 8 or len(parts[2]) < 20:
        return None
    return parts[1]


def matches(key: str, stored_hash: str) -> bool:
    return hmac.compare_digest(digest(key.strip()), stored_hash)
