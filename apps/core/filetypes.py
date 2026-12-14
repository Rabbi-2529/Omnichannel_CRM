"""What a file really is, read from its first bytes: never from its name or from what the browser
or a provider says. Used for every file that comes in (inbox, website chat, provider media).

    mime = filetypes.of_upload(upload)      # also sets upload.content_type to it
    if filetypes.is_blocked(mime): ...

The name only picks between formats that share one container (a .docx and a .xlsx are both zip
files). Anything not recognised is application/octet-stream: kept, offered only as a download.
"""

from __future__ import annotations

OCTET = "application/octet-stream"
HEAD_BYTES = 4096

# Programs and pages a browser or a computer would run. Never accepted, whatever the name says.
BLOCKED = frozenset(
    {
        "application/x-msdownload",
        "application/x-executable",
        "application/x-mach-binary",
        "application/java-archive",
        "application/vnd.android.package-archive",
        "image/svg+xml",
        "text/html",
    }
)

_PREFIXES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"%PDF-", "application/pdf"),
    (b"OggS", "audio/ogg"),
    (b"ID3", "audio/mpeg"),
    (b"#!AMR", "audio/amr"),
    (b"fLaC", "audio/flac"),
    (b"\x1a\x45\xdf\xa3", "video/webm"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/x-ole-storage"),
    (b"{\\rtf", "application/rtf"),
    (b"7z\xbc\xaf\x27\x1c", "application/x-7z-compressed"),
    (b"Rar!\x1a\x07", "application/vnd.rar"),
    (b"\x1f\x8b", "application/gzip"),
    (b"MZ", "application/x-msdownload"),
    (b"\x7fELF", "application/x-executable"),
    (b"\xcf\xfa\xed\xfe", "application/x-mach-binary"),
    (b"\xce\xfa\xed\xfe", "application/x-mach-binary"),
    (b"\xca\xfe\xba\xbe", "application/x-mach-binary"),
)
_RIFF = {b"WEBP": "image/webp", b"WAVE": "audio/wav", b"AVI ": "video/x-msvideo"}
_FTYP = {
    b"M4A ": "audio/mp4",
    b"M4B ": "audio/mp4",
    b"qt  ": "video/quicktime",
    b"heic": "image/heic",
    b"heix": "image/heic",
    b"mif1": "image/heif",
    b"avif": "image/avif",
}
_ZIP_BY_NAME = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".apk": "application/vnd.android.package-archive",
    ".jar": "application/java-archive",
}
_OLE_BY_NAME = {
    ".doc": "application/msword",
    ".xls": "application/vnd.ms-excel",
    ".ppt": "application/vnd.ms-powerpoint",
}
_TEXT_BY_NAME = {".csv": "text/csv", ".vcf": "text/vcard", ".ics": "text/calendar"}


def _extension(name: str) -> str:
    name = (name or "").lower().rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[1] if "." in name else ""


def _looks_like_text(head: bytes) -> bool:
    if not head or b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.start < len(head) - 4:  # only a character cut at the end of the sample is allowed
            return False
    return True


def detect(head: bytes, name: str = "") -> str:
    """The type of a file from its first bytes (and, for shared containers, its name)."""
    ext = _extension(name)
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return _ZIP_BY_NAME.get(ext, "application/zip")
    for prefix, mime in _PREFIXES:
        if head.startswith(prefix):
            if prefix == b"MZ" and b"\x00" not in head[:64]:
                continue  # a text that happens to start with "MZ"; programs have zero bytes here
            if mime == "application/x-ole-storage":
                return _OLE_BY_NAME.get(ext, OCTET)
            return mime
    if head[:4] == b"RIFF" and head[8:12] in _RIFF:
        return _RIFF[head[8:12]]
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand.startswith(b"3gp"):
            return "video/3gpp"
        return _FTYP.get(brand, "video/mp4")
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0:
        return "audio/aac"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "audio/mpeg"
    if _looks_like_text(head):
        start = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if start.startswith(b"<svg") or (start.startswith(b"<?xml") and b"<svg" in start):
            return "image/svg+xml"
        if start.startswith((b"<!doctype html", b"<html", b"<head", b"<body", b"<script")):
            return "text/html"
        return _TEXT_BY_NAME.get(ext, "text/plain")
    return OCTET


def is_blocked(mime: str) -> bool:
    return mime in BLOCKED


def of_upload(upload) -> str:
    """Reads the start of an uploaded file, puts it back, and records the real type on it."""
    position = upload.tell() if hasattr(upload, "tell") else 0
    upload.seek(0)
    head = upload.read(HEAD_BYTES)
    upload.seek(position)
    mime = detect(head, getattr(upload, "name", ""))
    upload.content_type = mime
    return mime


def of_bytes(data: bytes, name: str = "") -> str:
    return detect(data[:HEAD_BYTES], name)
