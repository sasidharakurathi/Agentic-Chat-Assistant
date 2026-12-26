"""Google Drive sources: added by a link, kept in sync (`rag/gdrive.py`).

- **A file** becomes one source, like an upload, named as it is in Drive.
  Its text is read at indexing time (`rag.ingest`), and the Drive version
  read is kept with it.
- **A folder** adds a source for each file in it that can be read (not its
  subfolders), up to `MAX_FOLDER_FILES`, and is watched: a file put in it
  later is added by the sync. Files that can't be read are counted.
- **The sync** (the worker's, hourly) looks each Drive source's file up. A
  newer version is reindexed. A file that was deleted or is no longer
  shared is marked with an error and keeps what it last indexed, and a
  version already approved keeps its own copy: Drive never removes a
  source, a builder does. Like every change to the knowledge, what the
  sync brings in reaches Chat with the next approved version, where the
  approval card's knowledge diff shows it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import BadRequest, Conflict
from app.logging import get_logger
from app.models.assistant import Assistant
from app.models.rag import DataSource, DataSourceStatus, DataSourceType
from app.rag import gdrive
from app.services import audit, data_sources

log = get_logger(__name__)

#: Files one folder adds, and the sync looks at, at most.
MAX_FOLDER_FILES = 200
#: Drive sources one sync looks up, oldest first.
SYNC_BATCH = 1_000
#: Left alone by the sync: indexing now, or waiting for its builder.
BUSY = (DataSourceStatus.pending, DataSourceStatus.processing, DataSourceStatus.held)
NAME_CHARS = 200


def _drive_id(source: DataSource) -> str:
    return str((source.config or {}).get("drive_id") or "")


async def _sources(
    session: AsyncSession, assistant_id: uuid.UUID | None = None
) -> list[DataSource]:
    stmt = select(DataSource).where(DataSource.type == DataSourceType.google_drive)
    if assistant_id is not None:
        stmt = stmt.where(DataSource.assistant_id == assistant_id)
    return list(await session.scalars(stmt.order_by(DataSource.created_at).limit(SYNC_BATCH)))


async def _create(
    session: AsyncSession,
    assistant: Assistant,
    found: gdrive.DriveFile,
    *,
    folder_id: str | None,
    user_id: uuid.UUID | None,
    ip: str | None,
) -> DataSource:
    source = DataSource(
        assistant_id=assistant.id,
        org_id=assistant.org_id,
        type=DataSourceType.google_drive,
        name=found.name[:NAME_CHARS],
        uri=found.link,
        bytes=found.size,
        status=DataSourceStatus.pending,
        config={"drive_id": found.id, "drive_mime": found.mime, "drive_folder_id": folder_id},
    )
    session.add(source)
    await session.flush()
    await audit.record(
        session,
        action="data_source.create",
        org_id=assistant.org_id,
        # None: the sync found it in a watched folder.
        actor_user_id=user_id,
        target_type="data_source",
        target_id=source.id,
        meta={"type": "google_drive", "folder": bool(folder_id), "sync": user_id is None},
        ip=ip,
    )
    await session.commit()
    await data_sources.queue_ingest(session, source)
    return source


@dataclass
class Added:
    sources: list[DataSource] = field(default_factory=list)
    skipped: int = 0
    already: int = 0


async def add(
    session: AsyncSession,
    *,
    assistant: Assistant,
    link: str,
    user_id: uuid.UUID,
    ip: str | None,
    drive: gdrive.Drive | None = None,
) -> Added:
    """A source for the file the link names, or one for each readable file
    in the folder it names. Raises BadRequest with what to do about it."""
    if not gdrive.enabled():
        raise BadRequest("Google Drive isn't set up on this server", code="drive_off")
    drive_id = gdrive.file_id(link)
    if drive_id is None:
        raise BadRequest("That isn't a link to a Google Drive file or folder", code="drive_link")
    drive = drive or gdrive.client()
    try:
        found = await drive.file(drive_id)
        files = await drive.folder(found.id, limit=MAX_FOLDER_FILES) if found.is_folder else []
    except gdrive.DriveError as exc:
        raise BadRequest(str(exc), code="drive_unreachable") from exc
    known = {_drive_id(s) for s in await _sources(session, assistant.id)}
    out = Added()
    if not found.is_folder:
        if not found.readable:
            raise BadRequest(
                "That kind of file can't be read: use a Doc, Sheet, Slides, PDF or Word file",
                code="drive_unreadable",
            )
        if found.id in known:
            raise Conflict("That file is a source of this assistant already", code="drive_known")
        out.sources.append(
            await _create(session, assistant, found, folder_id=None, user_id=user_id, ip=ip)
        )
        return out
    for f in files:
        if f.is_folder:
            continue
        if not f.readable:
            out.skipped += 1
        elif f.id in known:
            out.already += 1
        else:
            out.sources.append(
                await _create(session, assistant, f, folder_id=found.id, user_id=user_id, ip=ip)
            )
    if not out.sources and not out.already:
        raise BadRequest(
            "Nothing in that folder can be read: add Docs, Sheets, Slides, PDFs or Word files",
            code="drive_folder_empty",
        )
    return out


@dataclass
class Synced:
    checked: int = 0
    reindexed: int = 0
    missing: int = 0
    added: int = 0


async def sync(
    session: AsyncSession, *, drive: gdrive.Drive | None = None, now: datetime | None = None
) -> Synced:
    """Reindex what changed in Drive, mark what is gone, and add what was
    put in a watched folder."""
    out = Synced()
    if not gdrive.enabled():
        return out
    drive = drive or gdrive.client()
    now = now or datetime.now(UTC)
    rows = await _sources(session)
    changed: list[DataSource] = []
    for source in rows:
        config = dict(source.config or {})
        try:
            found = await drive.file(_drive_id(source))
        except gdrive.DriveNotFound as exc:
            if not config.get("drive_missing"):
                source.status, source.error = DataSourceStatus.error, str(exc)
                source.config = {**config, "drive_missing": True}
                out.missing += 1
            continue
        except gdrive.DriveError as exc:
            # Drive or the network: the next sync tries again.
            log.warning("drive_sync_lookup_failed", data_source_id=str(source.id), error=str(exc))
            continue
        out.checked += 1
        # Each version once: one that fails to index isn't tried every hour
        # (Reindex tries again).
        newer = found.version not in (config.get("drive_version"), config.get("drive_seen"))
        back = bool(config.get("drive_missing"))
        config["drive_checked_at"] = now.isoformat()
        if source.status not in BUSY and (newer or back):
            source.status, source.error = DataSourceStatus.pending, None
            config.update(drive_seen=found.version, drive_missing=False)
            changed.append(source)
        source.config = config
    await session.commit()
    for source in changed:
        await data_sources.queue_ingest(session, source)
    out.reindexed = len(changed)
    out.added = await _watched_folders(session, rows, drive)
    # The library's folders: new files become library items.
    from app.services import library

    out.added += await library.watch_folders(session, drive)
    return out


async def _watched_folders(
    session: AsyncSession, rows: list[DataSource], drive: gdrive.Drive
) -> int:
    """Add the readable files put in a folder an assistant added since."""
    known: dict[uuid.UUID, set[str]] = {}
    folders: set[tuple[uuid.UUID, str]] = set()
    for source in rows:
        known.setdefault(source.assistant_id, set()).add(_drive_id(source))
        folder = (source.config or {}).get("drive_folder_id")
        if folder:
            folders.add((source.assistant_id, str(folder)))
    added = 0
    for assistant_id, folder_id in sorted(folders):
        assistant = await session.get(Assistant, assistant_id)
        if assistant is None:  # pragma: no cover - deleted with its sources
            continue
        try:
            files = await drive.folder(folder_id, limit=MAX_FOLDER_FILES)
        except gdrive.DriveError as exc:
            log.warning("drive_sync_folder_failed", folder_id=folder_id, error=str(exc))
            continue
        for f in files:
            if f.is_folder or not f.readable or f.id in known[assistant_id]:
                continue
            await _create(session, assistant, f, folder_id=folder_id, user_id=None, ip=None)
            known[assistant_id].add(f.id)
            added += 1
    return added


__all__ = ["MAX_FOLDER_FILES", "Added", "Synced", "add", "sync"]
