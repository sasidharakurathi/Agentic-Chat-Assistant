"""Google Drive knowledge (`rag/gdrive.py`, `services.drive_sources`), against
a Drive faked at the HTTP layer.

- **Adding**: a link to a file makes one source; to a folder, one for each
  readable file in it (not subfolders), with what can't be read counted.
  Only with Drive set up; only editors.
- **Reading**: the service account signs in with its own key; Docs are
  exported as text, Sheets as CSV; the version read is kept.
- **Keeping in sync**: a newer version is reindexed once; a file deleted or
  unshared is marked, once, and comes back when shared again; a file put in
  a watched folder is added.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from app.db.session import get_sessionmaker
from app.models.rag import DataSource, DataSourceStatus
from app.rag import gdrive, ingest
from app.services import drive_sources
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import AsyncClient

from test_audiences import Org, _org  # type: ignore[import-not-found]
from test_knowledge_groups import queued  # type: ignore[import-not-found]  # noqa: F401

pytestmark = pytest.mark.anyio

API = "/api/v1"
ACCOUNT = "studio-reader@acme-kb.iam.gserviceaccount.com"
DOC, SHEET, PHOTO, FOLDER, SUB = (
    "doc1234567890",
    "sheet1234567890",
    "photo1234567890",
    "folder1234567890",
    "subfolder1234567",
)


class FakeDrive:
    """Drive's token and files endpoints, over a dict of files."""

    def __init__(self, public_key: Any) -> None:
        self.public_key = public_key
        self.files: dict[str, dict[str, Any]] = {
            FOLDER: {"name": "HR", "mimeType": gdrive.FOLDER, "version": "1"},
            DOC: {
                "name": "Refund policy",
                "mimeType": "application/vnd.google-apps.document",
                "version": "7",
                "parents": [FOLDER],
                "body": b"Refunds take 30 days.",
            },
            SHEET: {
                "name": "Price list",
                "mimeType": "application/vnd.google-apps.spreadsheet",
                "version": "3",
                "parents": [FOLDER],
                "body": b"item,price\nmug,12\n",
            },
            PHOTO: {
                "name": "Team.jpg",
                "mimeType": "image/jpeg",
                "version": "1",
                "parents": [FOLDER],
            },
            SUB: {
                "name": "Archive",
                "mimeType": gdrive.FOLDER,
                "version": "1",
                "parents": [FOLDER],
            },
        }
        self.exports: list[tuple[str, str]] = []

    def meta(self, fid: str) -> dict[str, Any]:
        f = self.files[fid]
        return {
            "id": fid,
            "name": f["name"],
            "mimeType": f["mimeType"],
            "version": f["version"],
            "modifiedTime": "2026-10-28T09:00:00Z",
            "webViewLink": f"https://docs.google.com/d/{fid}",
            "trashed": f.get("trashed", False),
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "oauth2.googleapis.com":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            claims = jwt.decode(
                form["assertion"], self.public_key, algorithms=["RS256"], audience=gdrive.TOKEN_URL
            )
            assert (claims["iss"], claims["scope"]) == (ACCOUNT, gdrive.SCOPE)
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer tok"
        path = url.path.removeprefix("/drive/v3/files")
        if path == "":
            parent = url.params["q"].split("'")[1]
            kids = [fid for fid, f in self.files.items() if parent in f.get("parents", [])]
            return httpx.Response(200, json={"files": [self.meta(fid) for fid in sorted(kids)]})
        fid, _, action = path.strip("/").partition("/")
        if fid not in self.files:
            return httpx.Response(404, json={"error": {"code": 404}})
        if action == "export":
            self.exports.append((fid, url.params["mimeType"]))
            return httpx.Response(200, content=self.files[fid]["body"])
        if url.params.get("alt") == "media":
            return httpx.Response(200, content=self.files[fid]["body"])
        return httpx.Response(200, json=self.meta(fid))


@pytest.fixture
def drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeDrive:
    """Drive set up with a service account key, and the fake behind it."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    key = tmp_path / "drive-key.json"
    key.write_text(
        json.dumps({"type": "service_account", "client_email": ACCOUNT, "private_key": pem}),
        encoding="utf-8",
    )
    monkeypatch.setattr("app.config.settings.google_drive_credentials_file", str(key))
    gdrive._key.cache_clear()
    fake = FakeDrive(private.public_key())
    client = gdrive.Drive(transport=httpx.MockTransport(fake.handle))
    monkeypatch.setattr(gdrive, "client", lambda: client)
    yield fake
    gdrive._key.cache_clear()


@pytest.fixture
async def org(client: AsyncClient) -> Org:
    return await _org(client)


async def _assistant(client: AsyncClient, org: Org) -> str:
    r = await client.post(f"{API}/assistants", json={"name": "Desk"}, headers=org.h("builder"))
    return str(r.json()["id"])


async def _add(client: AsyncClient, org: Org, aid: str, link: str, who: str = "builder") -> Any:
    return await client.post(
        f"{API}/assistants/{aid}/data-sources/google-drive", json={"link": link}, headers=org.h(who)
    )


async def _indexed(sid: str) -> DataSource:
    """Run the fetch step as ingestion would, and mark it indexed."""
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, uuid.UUID(sid))
        assert source is not None
        fetched = await ingest._fetch(source)
        source.status = DataSourceStatus.ready
        await s.commit()
        source.ingest_text = fetched.parsed.text  # type: ignore[attr-defined]
        return source


async def _source(sid: str) -> DataSource:
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, uuid.UUID(sid))
        assert source is not None
        return source


async def _sync() -> drive_sources.Synced:
    async with get_sessionmaker()() as s:
        return await drive_sources.sync(s)


def test_a_link_names_its_file_or_folder() -> None:
    assert gdrive.file_id(f"https://docs.google.com/document/d/{DOC}/edit?tab=t.0") == DOC
    assert gdrive.file_id(f"https://docs.google.com/spreadsheets/d/{SHEET}/edit#gid=0") == SHEET
    assert gdrive.file_id(f"https://drive.google.com/file/d/{DOC}/view?usp=sharing") == DOC
    assert gdrive.file_id(f"https://drive.google.com/drive/folders/{FOLDER}") == FOLDER
    assert gdrive.file_id(f"https://drive.google.com/open?id={DOC}") == DOC
    assert gdrive.file_id(DOC) == DOC
    assert gdrive.file_id("https://example.com/not-drive") is None


async def test_a_doc_is_added_read_as_text_and_its_version_kept(
    client: AsyncClient,
    org: Org,
    drive: FakeDrive,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    status = await client.get(f"{API}/google-drive", headers=org.h("builder"))
    assert status.json() == {"enabled": True, "account": ACCOUNT}
    aid = await _assistant(client, org)
    r = await _add(client, org, aid, f"https://docs.google.com/document/d/{DOC}/edit")
    assert r.status_code == 201, r.text
    (made,) = r.json()["sources"]
    assert (made["type"], made["name"], made["status"]) == (
        "google_drive",
        "Refund policy",
        "pending",
    )
    assert uuid.UUID(made["id"]) in queued

    source = await _indexed(made["id"])
    assert source.ingest_text == "Refunds take 30 days."  # type: ignore[attr-defined]
    assert drive.exports == [(DOC, "text/plain")]
    assert (source.config["drive_version"], source.uri) == ("7", f"https://docs.google.com/d/{DOC}")

    again = await _add(client, org, aid, DOC)
    assert again.status_code == 409
    nope = await _add(client, org, aid, DOC, who="builder2")
    assert nope.status_code == 403, "only the assistant's editors"


async def test_a_folder_adds_its_readable_files_and_counts_the_rest(
    client: AsyncClient,
    org: Org,
    drive: FakeDrive,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    aid = await _assistant(client, org)
    r = await _add(client, org, aid, f"https://drive.google.com/drive/folders/{FOLDER}")
    assert r.status_code == 201, r.text
    assert sorted(s["name"] for s in r.json()["sources"]) == ["Price list", "Refund policy"]
    assert (r.json()["skipped"], r.json()["already"]) == (1, 0), "the photo; not the subfolder"
    sheet = next(s for s in r.json()["sources"] if s["name"] == "Price list")
    read = await _indexed(sheet["id"])
    assert "mug,12" in read.ingest_text  # type: ignore[attr-defined]
    assert (SHEET, "text/csv") in drive.exports

    twice = await _add(client, org, aid, FOLDER)
    assert (twice.json()["sources"], twice.json()["already"]) == ([], 2)


async def test_nothing_is_added_without_drive_or_from_what_cant_be_read(
    client: AsyncClient,
    org: Org,
    drive: FakeDrive,
    monkeypatch: pytest.MonkeyPatch,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    aid = await _assistant(client, org)
    photo = await _add(client, org, aid, PHOTO)
    assert (photo.status_code, photo.json()["error"]["code"]) == (400, "drive_unreadable")
    drive.files["binned1234567890"] = {
        "name": "Old policy",
        "mimeType": "application/vnd.google-apps.document",
        "version": "2",
        "trashed": True,
    }
    binned = await _add(client, org, aid, "binned1234567890")
    assert "trash" in binned.json()["error"]["message"]
    bad = await _add(client, org, aid, "https://example.com/x")
    assert bad.json()["error"]["code"] == "drive_link"
    gone = await _add(client, org, aid, "missing1234567890")
    assert gone.json()["error"]["code"] == "drive_unreachable"
    assert ACCOUNT in gone.json()["error"]["message"], "says who to share it with"
    monkeypatch.setattr("app.config.settings.google_drive_credentials_file", "")
    off = await _add(client, org, aid, DOC)
    assert off.json()["error"]["code"] == "drive_off"
    status = await client.get(f"{API}/google-drive", headers=org.h("builder"))
    assert status.json() == {"enabled": False, "account": None}


async def test_the_sync_reindexes_new_versions_marks_the_gone_and_adds_the_new(
    client: AsyncClient,
    org: Org,
    drive: FakeDrive,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    aid = await _assistant(client, org)
    added = (await _add(client, org, aid, FOLDER)).json()["sources"]
    doc = next(s["id"] for s in added if s["name"] == "Refund policy")
    sheet = next(s["id"] for s in added if s["name"] == "Price list")
    for sid in (doc, sheet):
        await _indexed(sid)
    queued.clear()

    quiet = await _sync()
    assert (quiet.checked, quiet.reindexed, quiet.missing, quiet.added) == (2, 0, 0, 0)
    assert queued == []
    assert (await _source(doc)).drive_synced_at is not None

    drive.files[DOC].update(version="8", body=b"Refunds take 14 days.")
    del drive.files[SHEET]
    drive.files["new1234567890"] = {
        "name": "Exchanges",
        "mimeType": "application/vnd.google-apps.document",
        "version": "1",
        "parents": [FOLDER],
        "body": b"Exchanges within 60 days.",
    }
    moved = await _sync()
    assert (moved.reindexed, moved.missing, moved.added) == (1, 1, 1)
    assert uuid.UUID(doc) in queued
    assert (await _source(doc)).status is DataSourceStatus.pending
    gone = await _source(sheet)
    assert gone.status is DataSourceStatus.error and ACCOUNT in (gone.error or "")

    # The new version fails to index: it isn't tried again every hour.
    async with get_sessionmaker()() as s:
        failed = await s.get(DataSource, uuid.UUID(doc))
        assert failed is not None
        failed.status = DataSourceStatus.error
        await s.commit()
    queued.clear()
    later = await _sync()
    assert (later.reindexed, later.missing, later.added) == (0, 0, 0), "each change once"
    assert uuid.UUID(doc) not in queued
    # A newer one is; and one newer still waits while that is indexed.
    drive.files[DOC]["version"] = "9"
    assert (await _sync()).reindexed == 1
    drive.files[DOC]["version"] = "10"
    queued.clear()
    busy = await _sync()
    assert (busy.reindexed, queued) == (0, []), "already waiting to be indexed"

    drive.files[SHEET] = {
        "name": "Price list",
        "mimeType": "application/vnd.google-apps.spreadsheet",
        "version": "3",
        "parents": [FOLDER],
        "body": b"item,price\n",
    }
    back = await _sync()
    assert back.reindexed == 1 and uuid.UUID(sheet) in queued, "shared again: read again"
