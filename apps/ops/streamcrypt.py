"""Encrypting backups as a stream (a database dump can be many GB, so never all in memory).

Format:  MAGIC (8 bytes) | nonce prefix (7 random bytes) | chunk | chunk | ...
         chunk = length (4 bytes, big endian) | AES-256-GCM(chunk of up to 1 MiB)

Each chunk's nonce is prefix + its number (4 bytes) + 1 if it is the last chunk, else 0, and the
MAGIC is authenticated with every chunk. So a changed, reordered, cut-off or extended file is
refused, not half-restored.

The key is BACKUP_ENCRYPTION_KEY: 32 random bytes, url-safe base64 (make one with
`python manage.py backup --new-key`). Keep a copy away from the server: without it no backup can
be read.
"""

from __future__ import annotations

import base64
import os
import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"OCRMBK1\n"
CHUNK = 1024 * 1024
TAG = 16


class BackupKeyError(ValueError):
    pass


class DecryptError(ValueError):
    pass


def new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def load_key(text: str) -> bytes:
    try:
        key = base64.urlsafe_b64decode((text or "").encode())
    except (ValueError, TypeError) as exc:
        raise BackupKeyError("BACKUP_ENCRYPTION_KEY is not valid base64") from exc
    if len(key) != 32:
        raise BackupKeyError("BACKUP_ENCRYPTION_KEY must be 32 bytes (url-safe base64)")
    return key


def _nonce(prefix: bytes, number: int, last: bool) -> bytes:
    return prefix + struct.pack(">I", number) + (b"\x01" if last else b"\x00")


class EncryptingWriter:
    """A write-only file object: what is written goes encrypted into `target`."""

    def __init__(self, target, key: bytes):
        self.target = target
        self.aead = AESGCM(key)
        self.prefix = os.urandom(7)
        self.buffer = bytearray()
        self.number = 0
        self.closed = False
        target.write(MAGIC + self.prefix)

    def writable(self) -> bool:
        return True

    def _emit(self, data: bytes, last: bool) -> None:
        sealed = self.aead.encrypt(_nonce(self.prefix, self.number, last), data, MAGIC)
        self.target.write(struct.pack(">I", len(sealed)) + sealed)
        self.number += 1

    def write(self, data) -> int:
        self.buffer += data
        while len(self.buffer) > CHUNK:  # keep at least one byte back: the last chunk is flagged
            self._emit(bytes(self.buffer[:CHUNK]), last=False)
            del self.buffer[:CHUNK]
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        if self.closed:
            return
        self._emit(bytes(self.buffer), last=True)
        self.buffer.clear()
        self.closed = True


class DecryptingReader:
    """A read-only file object over an encrypted backup."""

    def __init__(self, source, key: bytes):
        self.source = source
        self.aead = AESGCM(key)
        head = source.read(len(MAGIC) + 7)
        if len(head) != len(MAGIC) + 7 or not head.startswith(MAGIC):
            raise DecryptError("not a backup file of this CRM")
        self.prefix = head[len(MAGIC) :]
        self.number = 0
        self.chunk = b""  # the current decrypted chunk
        self.pos = 0  # how much of it was read
        self.done = False

    def readable(self) -> bool:
        return True

    def _next(self) -> None:
        size_bytes = self.source.read(4)
        if len(size_bytes) != 4:
            raise DecryptError("the backup file is cut off")
        (size,) = struct.unpack(">I", size_bytes)
        if size < TAG or size > CHUNK + TAG:
            raise DecryptError("the backup file is damaged")
        sealed = self.source.read(size)
        if len(sealed) != size:
            raise DecryptError("the backup file is cut off")
        for last in (False, True):
            try:
                plain = self.aead.decrypt(_nonce(self.prefix, self.number, last), sealed, MAGIC)
            except InvalidTag:  # try the other flag, then give up
                continue
            self.number += 1
            self.chunk, self.pos = plain, 0
            if last:
                if self.source.read(1):
                    raise DecryptError("the backup file has data after its end")
                self.done = True
            return
        raise DecryptError("the backup file is damaged or the key is wrong")

    def read(self, size: int = -1) -> bytes:
        out = bytearray()
        while size < 0 or len(out) < size:
            if self.pos >= len(self.chunk):
                if self.done:
                    break
                self._next()
                continue
            left = len(self.chunk) - self.pos
            take = left if size < 0 else min(size - len(out), left)
            out += self.chunk[self.pos : self.pos + take]
            self.pos += take
        return bytes(out)

    def close(self) -> None:
        pass
