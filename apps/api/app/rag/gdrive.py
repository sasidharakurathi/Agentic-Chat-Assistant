"""Google Drive, read by the platform's own service account.

- **Who reads it**: a Google service account the operator sets up
  (its JSON key: `GOOGLE_DRIVE_CREDENTIALS_JSON`, or a file named by
  `GOOGLE_DRIVE_CREDENTIALS_FILE`). A builder shares a file
  or a folder with its email address, as a Viewer, and adds it by its link.
  Nobody's own Google account is used, and the service account sees only
  what was shared with it. Read-only (`drive.readonly`).
- **What is read**: Google Docs and Slides are exported as text, Sheets as
  CSV (Drive exports the first sheet); PDFs, Word files, text, Markdown and
  HTML are downloaded and parsed as an upload would be. Anything else is
  refused.
- **The addresses are Google's own**, fixed here, never a builder's: so no
  SSRF guard, just timeouts and the upload size cap.

`services.drive_sources` adds and syncs the sources; this module only talks
to Drive.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import jwt

from app.config import settings

SCOPE = "https://www.googleapis.com/auth/drive.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
TIMEOUT_S = 30.0
#: As an upload (`services.data_sources`): 50 MB.
MAX_BYTES = 50 * 1024 * 1024
#: The metadata every call asks for.
FIELDS = "id,name,mimeType,version,modifiedTime,size,trashed,webViewLink"
#: A token is renewed this long before Google says it expires.
TOKEN_MARGIN_S = 120

FOLDER = "application/vnd.google-apps.folder"
#: Google's own formats, and what each is exported as.
EXPORTS = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.presentation": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
}
#: Files kept in Drive as they are, read as an upload of that type.
DOWNLOADS = {
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "text/plain",
    "text/markdown",
    "text/html",
    "text/csv",
}

_ID = r"[A-Za-z0-9_-]{10,}"
_LINKS = (
    re.compile(rf"/(?:document|spreadsheets|presentation|file|forms)/d/({_ID})"),
    re.compile(rf"/folders/({_ID})"),
    re.compile(rf"[?&]id=({_ID})"),
)


class DriveError(Exception):
    """Drive couldn't give us the file; the message says why, in words a
    builder can act on."""


class DriveNotFound(DriveError):
    """Deleted, or not shared with the service account (Drive says 404 for
    both)."""


def enabled() -> bool:
    return bool(settings.google_drive_credentials_json or settings.google_drive_credentials_file)


@lru_cache(maxsize=1)
def _key(raw: str, path: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(raw or Path(path).read_text(encoding="utf-8"))
    if not data.get("client_email") or not data.get("private_key"):
        raise DriveError("The Google Drive key isn't a service account key")
    return data


def _service_key() -> dict[str, Any]:
    return _key(settings.google_drive_credentials_json, settings.google_drive_credentials_file)


def account_email() -> str | None:
    """Who builders share files with; None when Drive is off or the key
    can't be read."""
    if not enabled():
        return None
    try:
        return str(_service_key()["client_email"])
    except (OSError, ValueError, DriveError):
        return None


def file_id(link: str) -> str | None:
    """The id in a Drive or Docs link, or a bare id."""
    text = link.strip()
    for pattern in _LINKS:
        found = pattern.search(text)
        if found:
            return found.group(1)
    return text if re.fullmatch(_ID, text) else None


@dataclass
class DriveFile:
    id: str
    name: str
    mime: str
    version: str
    modified: str
    link: str
    size: int | None = None

    @property
    def is_folder(self) -> bool:
        return self.mime == FOLDER

    @property
    def readable(self) -> bool:
        return self.mime in EXPORTS or self.mime in DOWNLOADS

    @property
    def read_as(self) -> str:
        """The MIME type of what we read: the export's, or the file's."""
        return EXPORTS.get(self.mime, self.mime)

    @classmethod
    def of(cls, data: dict[str, Any]) -> DriveFile:
        size = data.get("size")
        return cls(
            id=str(data["id"]),
            name=str(data.get("name") or data["id"]),
            mime=str(data.get("mimeType") or ""),
            version=str(data.get("version") or ""),
            modified=str(data.get("modifiedTime") or ""),
            link=str(data.get("webViewLink") or f"https://drive.google.com/open?id={data['id']}"),
            size=int(size) if size is not None else None,
        )


class Drive:
    """A client with its own token. `transport` is for tests."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._token: tuple[str, float] | None = None

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=TIMEOUT_S, transport=self._transport)

    async def _bearer(self) -> str:
        if self._token and self._token[1] > time.time() + TOKEN_MARGIN_S:
            return self._token[0]
        if not enabled():
            raise DriveError("Google Drive isn't set up on this server")
        try:
            key = _service_key()
        except (OSError, ValueError) as exc:
            raise DriveError("The Google Drive key can't be read") from exc
        now = int(time.time())
        assertion = jwt.encode(
            {
                "iss": key["client_email"],
                "scope": SCOPE,
                "aud": key.get("token_uri") or TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            },
            key["private_key"],
            algorithm="RS256",
        )
        async with self._client() as client:
            r = await client.post(
                str(key.get("token_uri") or TOKEN_URL),
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                    "assertion": assertion,
                },
            )
        if r.status_code != httpx.codes.OK:
            raise DriveError("Google refused the service account's key")
        body = r.json()
        self._token = (str(body["access_token"]), time.time() + float(body.get("expires_in", 3600)))
        return self._token[0]

    async def _get(self, path: str, **params: Any) -> httpx.Response:
        headers = {"Authorization": f"Bearer {await self._bearer()}"}
        async with self._client() as client:
            r = await client.get(f"{API}{path}", params=params, headers=headers)
        if r.status_code == httpx.codes.NOT_FOUND:
            raise DriveNotFound(
                "Drive can't find it: it was deleted, or it isn't shared with "
                f"{account_email() or 'the service account'}"
            )
        if r.status_code == httpx.codes.FORBIDDEN:
            raise DriveError("Drive refused to give it: check it's shared as a Viewer")
        if r.status_code >= httpx.codes.BAD_REQUEST:
            raise DriveError(f"Drive answered HTTP {r.status_code}")
        return r

    async def file(self, drive_id: str) -> DriveFile:
        r = await self._get(f"/files/{drive_id}", fields=FIELDS, supportsAllDrives="true")
        data = r.json()
        if data.get("trashed"):
            raise DriveNotFound("It is in the Drive trash")
        return DriveFile.of(data)

    async def folder(self, folder_id: str, *, limit: int) -> list[DriveFile]:
        """The files directly in a folder (not its subfolders), up to `limit`."""
        out: list[DriveFile] = []
        token: str | None = None
        while len(out) < limit:
            params: dict[str, Any] = {
                "q": f"'{folder_id}' in parents and trashed = false",
                "fields": f"nextPageToken,files({FIELDS})",
                "pageSize": min(100, limit - len(out)),
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
                "orderBy": "name",
            }
            if token:
                params["pageToken"] = token
            body = (await self._get("/files", **params)).json()
            out += [DriveFile.of(f) for f in body.get("files", [])]
            token = body.get("nextPageToken")
            if not token:
                break
        return out[:limit]

    async def content(self, f: DriveFile) -> bytes:
        """What the file says: Google's formats exported, the rest downloaded."""
        if f.mime in EXPORTS:
            r = await self._get(f"/files/{f.id}/export", mimeType=EXPORTS[f.mime])
        elif f.mime in DOWNLOADS:
            if f.size is not None and f.size > MAX_BYTES:
                raise DriveError(f"It is over {MAX_BYTES // (1024 * 1024)} MB")
            r = await self._get(f"/files/{f.id}", alt="media", supportsAllDrives="true")
        else:
            raise DriveError(
                "That kind of file can't be read: use a Doc, Sheet, Slides, PDF or Word file"
            )
        if len(r.content) > MAX_BYTES:
            raise DriveError(f"It is over {MAX_BYTES // (1024 * 1024)} MB")
        return r.content


@lru_cache(maxsize=1)
def client() -> Drive:
    """The worker's and the API's one client, so its token is reused."""
    return Drive()


__all__ = [
    "DOWNLOADS",
    "EXPORTS",
    "FOLDER",
    "Drive",
    "DriveError",
    "DriveFile",
    "DriveNotFound",
    "account_email",
    "client",
    "enabled",
    "file_id",
]
