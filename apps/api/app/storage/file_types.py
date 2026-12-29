"""What an uploaded file really is, and how a link to it may serve it.

Uploads used to be stored with the content type the browser sent, and
citation links served them with that type from the app's own origin. A
builder could therefore upload ``text/html`` with a script in it; when an
admin opened the citation, the script ran as the app and could read the
sign-in tokens in localStorage (gap review, ``minio-same-origin-stored-xss``).

Two rules close it:

* **At upload**, the server decides the type from the bytes (a PDF's
  signature, a Word file's own structure, otherwise text), with the file
  name only choosing between text formats. The browser's claim is ignored
  except as that same tie-break. Anything else is refused.
* **When minting a link**, the server chooses how the file is served: a PDF
  opens in the browser, a Word file downloads, and every text format,
  HTML included, is shown as plain text, so nothing in it can run. This
  covers files stored before the fix too, because it never trusts the
  stored type.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PLAIN = "text/plain; charset=utf-8"

#: What the upload form tells people when a file is refused.
SUPPORTED = "PDF, Word (.docx), HTML, Markdown or plain text"

_HTML_EXT = (".html", ".htm")
# Printable bytes: ASCII 32-126 and, in Windows-1252 and Latin-1, 160 up.
_ASCII_PRINTABLE = range(32, 127)
_LATIN_PRINTABLE_FROM = 160
#: Share of printable bytes for a non-UTF-8 opening to still count as text.
_TEXT_SHARE = 0.95
#: A UTF-8 character is at most 4 bytes, so one cut by the slice starts here.
_CUT_CHAR = 3
_MARKDOWN_EXT = (".md", ".markdown")


@dataclass(frozen=True)
class FileKind:
    #: Stored with the object and used by ingest to pick a parser
    #: (rag/parsers/dispatch.py keys on exactly these).
    mime: str
    #: The type a link serves it as. Never an active type.
    serve_type: str
    disposition: Literal["inline", "attachment"]


PDF_KIND = FileKind("application/pdf", "application/pdf", "inline")
DOCX_KIND = FileKind(DOCX, DOCX, "attachment")
HTML_KIND = FileKind("text/html", _PLAIN, "inline")
MARKDOWN_KIND = FileKind("text/markdown", _PLAIN, "inline")
TEXT_KIND = FileKind("text/plain", _PLAIN, "inline")
#: Anything a link cannot vouch for downloads as opaque bytes.
UNKNOWN_KIND = FileKind("application/octet-stream", "application/octet-stream", "attachment")


class UnsupportedUpload(ValueError):
    """The bytes are not one of the formats the knowledge base can read."""


def _ext(filename: str) -> str:
    name = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
    return name[name.rfind(".") :] if "." in name else ""


def _is_pdf(content: bytes) -> bool:
    # The spec lets the header sit anywhere in the first 1024 bytes.
    return b"%PDF-" in content[:1024]


def _is_docx(content: bytes) -> bool:
    if not content.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            return "word/document.xml" in z.namelist()
    except zipfile.BadZipFile:
        return False


def _is_text(content: bytes) -> bool:
    """Text has no NUL bytes in its opening (binary formats nearly always do),
    and decodes as UTF-8. A Windows-1252 file with a stray byte would fail the
    second check; it is accepted when the opening is otherwise printable."""
    head = content[:8192]
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError as exc:
        # A multi-byte character cut by the 8192-byte slice is still text.
        if exc.start >= len(head) - _CUT_CHAR:
            return True
    printable = sum(
        1 for b in head if b in b"\t\n\r" or b in _ASCII_PRINTABLE or b >= _LATIN_PRINTABLE_FROM
    )
    return printable / max(1, len(head)) > _TEXT_SHARE


def classify_upload(filename: str, content: bytes, claimed: str = "") -> FileKind:
    """The kind an upload really is, or ``UnsupportedUpload``."""
    if _is_pdf(content):
        return PDF_KIND
    if _is_docx(content):
        return DOCX_KIND
    if content and _is_text(content):
        ext, hint = _ext(filename), claimed.split(";", 1)[0].strip().lower()
        if ext in _HTML_EXT or (not ext and hint == "text/html"):
            return HTML_KIND
        if ext in _MARKDOWN_EXT or (not ext and hint == "text/markdown"):
            return MARKDOWN_KIND
        return TEXT_KIND
    raise UnsupportedUpload(f"This file can't be added. Use {SUPPORTED}.")


def serve_kind(filename: str, stored_type: str) -> FileKind:
    """How a link serves a stored file. Decided from what upload would have
    recorded, never trusting the stored type to be safe: a row from before the
    fix may hold whatever a browser claimed (``text/html`` included)."""
    stored = stored_type.split(";", 1)[0].strip().lower()
    ext = _ext(filename)
    # Safe whatever the bytes really are: a browser never runs a PDF or a
    # downloaded Word file as a page.
    if stored == "application/pdf":
        return PDF_KIND
    if stored == DOCX:
        return DOCX_KIND
    if stored.startswith("text/") or ext in (*_HTML_EXT, *_MARKDOWN_EXT, ".txt"):
        return TEXT_KIND
    return UNKNOWN_KIND


def content_disposition(kind: FileKind, filename: str) -> str:
    """``inline``/``attachment`` with the name, safe for any characters: an
    ASCII fallback plus the RFC 6266 / RFC 5987 UTF-8 form."""
    name = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] or "file"
    ascii_name = "".join(c if ord(c) in _ASCII_PRINTABLE and c not in '"\\' else "_" for c in name)
    return f"{kind.disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name, safe='')}"


__all__ = [
    "DOCX",
    "DOCX_KIND",
    "HTML_KIND",
    "MARKDOWN_KIND",
    "PDF_KIND",
    "SUPPORTED",
    "TEXT_KIND",
    "UNKNOWN_KIND",
    "FileKind",
    "UnsupportedUpload",
    "classify_upload",
    "content_disposition",
    "serve_kind",
]
