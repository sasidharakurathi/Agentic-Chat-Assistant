"""The organisation's knowledge library (`models.library`).

A document kept once (the HR handbook, the holiday list) and used by many
assistants, each through a linked copy: an ordinary source of that
assistant, indexed into it like any other (so a live version keeps the copy
an admin approved, and a delete is refused while one answers from it).

- **Keeping in step**: renaming an item, changing who may read it, its
  owner or its review interval changes every copy; reindexing it reindexes
  every copy; marking it reviewed marks them all. Drive files are checked by
  the Drive sync copy by copy, and an item's Drive folder is watched for new
  files, which become new items. Each change reaches Chat with each
  assistant's next approved version, like any change to its knowledge.
- **No double cost**: a copy reuses the embeddings and context notes its
  siblings already paid for (`sibling_documents`; ingestion keeps the same
  checks it has for a source's own earlier copy).
- **On an assistant** a copy is read-only but for removing it (refused while
  a live or submitted version answers from it, as for any source) and
  reindexing it. Its access, owner and review are the item's.
- **Deleting an item** is refused while any assistant still uses it. A
  file's object is the item's: removing a copy never deletes it.
- **Who**: builders see the library and add to it, and attach an item to an
  assistant they edit; whoever added an item, its owner (or a member of its
  owning group) and admins change or delete it.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import BadRequest, Conflict, NotFound
from app.logging import get_logger
from app.models.assistant import Assistant
from app.models.enums import MemberRole
from app.models.group import Group, GroupMember
from app.models.library import LibrarySource
from app.models.membership import Membership
from app.models.rag import DataSource, DataSourceStatus, DataSourceType, Document
from app.rag import gdrive
from app.schemas.data_source import SourceAccess, SourceOwnerOut, SourceStewardship
from app.schemas.library import LibraryItemOut, LibraryUseOut
from app.services import audit, data_sources, source_reviews
from app.storage import delete_object, put_object
from app.storage.file_types import UnsupportedUpload, classify_upload

log = get_logger(__name__)

NAME_MAX = 200
#: As an assistant's own upload.
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
#: Files one Drive folder adds to the library, at most.
MAX_FOLDER_FILES = 200


# ── who ──────────────────────────────────────────────────────


async def may_manage(session: AsyncSession, item: LibrarySource, membership: Membership) -> bool:
    """Admins, whoever added it, and its owner or owning group."""
    if membership.role.satisfies(MemberRole.admin):
        return True
    if membership.user_id in (item.created_by, item.owner_user_id):
        return True
    if item.owner_group_id is None:
        return False
    found = await session.scalar(
        select(GroupMember.id).where(
            GroupMember.group_id == item.owner_group_id,
            GroupMember.user_id == membership.user_id,
        )
    )
    return found is not None


async def get(session: AsyncSession, org_id: uuid.UUID, item_id: uuid.UUID) -> LibrarySource:
    item = await session.get(LibrarySource, item_id)
    if item is None or item.org_id != org_id:
        raise NotFound("Library item not found", code="library_item_not_found")
    return item


async def copies_of(session: AsyncSession, item_id: uuid.UUID) -> list[DataSource]:
    return list(
        await session.scalars(
            select(DataSource)
            .where(DataSource.library_source_id == item_id)
            .order_by(DataSource.created_at)
        )
    )


# ── adding ───────────────────────────────────────────────────


async def _added(
    session: AsyncSession, item: LibrarySource, user_id: uuid.UUID | None, ip: str | None
) -> LibrarySource:
    session.add(item)
    await session.flush()
    await audit.record(
        session,
        action="library.create",
        org_id=item.org_id,
        actor_user_id=user_id,
        target_type="library_source",
        target_id=item.id,
        meta={"type": item.type.value, "name": item.name},
        ip=ip,
    )
    await session.commit()
    return item


def _item(
    org_id: uuid.UUID, kind: DataSourceType, name: str, user_id: uuid.UUID | None
) -> LibrarySource:
    return LibrarySource(
        org_id=org_id,
        type=kind,
        name=name.strip()[:NAME_MAX],
        created_by=user_id,
        config={},
        everyone=True,
        group_ids=[],
    )


async def add_text(
    session: AsyncSession,
    org_id: uuid.UUID,
    *,
    name: str,
    text: str,
    user_id: uuid.UUID,
    ip: str | None,
) -> LibrarySource:
    item = _item(org_id, DataSourceType.text, name, user_id)
    item.config = {"text": text}
    item.bytes = len(text.encode("utf-8"))
    return await _added(session, item, user_id, ip)


async def add_url(
    session: AsyncSession,
    org_id: uuid.UUID,
    *,
    name: str,
    url: str,
    user_id: uuid.UUID,
    ip: str | None,
) -> LibrarySource:
    item = _item(org_id, DataSourceType.url, name, user_id)
    item.uri = url.strip()
    return await _added(session, item, user_id, ip)


async def add_upload(
    session: AsyncSession,
    org_id: uuid.UUID,
    *,
    filename: str,
    content: bytes,
    content_type: str,
    user_id: uuid.UUID,
    ip: str | None,
) -> LibrarySource:
    if len(content) > MAX_UPLOAD_BYTES:
        raise BadRequest(
            f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit",
            code="file_too_large",
        )
    try:
        kind = classify_upload(filename, content, content_type)
    except UnsupportedUpload as exc:
        raise BadRequest(str(exc), code="unsupported_file_type") from exc
    item = _item(org_id, DataSourceType.file, filename, user_id)
    item.bytes = len(content)
    item.config = {
        "content_type": kind.mime,
        "checksum": hashlib.sha256(content).hexdigest(),
    }
    session.add(item)
    await session.flush()
    safe = filename.replace("/", "_").replace("\\", "_") or "upload"
    item.object_key = f"library/{org_id}/{item.id}/{safe}"
    await put_object(item.object_key, content, kind.mime)
    return await _added(session, item, user_id, ip)


@dataclass
class DriveAdded:
    items: list[LibrarySource] = field(default_factory=list)
    skipped: int = 0
    already: int = 0


def _drive_item(
    org_id: uuid.UUID, f: gdrive.DriveFile, folder_id: str | None, user_id: uuid.UUID | None
) -> LibrarySource:
    item = _item(org_id, DataSourceType.google_drive, f.name, user_id)
    item.uri = f.link
    item.bytes = f.size
    item.config = {"drive_id": f.id, "drive_mime": f.mime, "drive_folder_id": folder_id}
    return item


async def _drive_known(session: AsyncSession, org_id: uuid.UUID) -> set[str]:
    rows = await session.scalars(
        select(LibrarySource).where(
            LibrarySource.org_id == org_id, LibrarySource.type == DataSourceType.google_drive
        )
    )
    return {str((r.config or {}).get("drive_id") or "") for r in rows}


async def add_drive(
    session: AsyncSession,
    org_id: uuid.UUID,
    *,
    link: str,
    user_id: uuid.UUID,
    ip: str | None,
    drive: gdrive.Drive | None = None,
) -> DriveAdded:
    """A Drive file, or each readable file in a Drive folder (watched for
    new ones), as library items."""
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
    known = await _drive_known(session, org_id)
    out = DriveAdded()
    if not found.is_folder:
        if not found.readable:
            raise BadRequest(
                "That kind of file can't be read: use a Doc, Sheet, Slides, PDF or Word file",
                code="drive_unreadable",
            )
        if found.id in known:
            raise Conflict("That file is in the library already", code="drive_known")
        out.items.append(
            await _added(session, _drive_item(org_id, found, None, user_id), user_id, ip)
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
            item = _drive_item(org_id, f, found.id, user_id)
            out.items.append(await _added(session, item, user_id, ip))
    if not out.items and not out.already:
        raise BadRequest(
            "Nothing in that folder can be read: add Docs, Sheets, Slides, PDFs or Word files",
            code="drive_folder_empty",
        )
    return out


async def watch_folders(session: AsyncSession, drive: gdrive.Drive) -> int:
    """The Drive sync's part: readable files put since in a folder the
    library added become items of their own (attached to nothing yet)."""
    rows = list(
        await session.scalars(
            select(LibrarySource).where(LibrarySource.type == DataSourceType.google_drive)
        )
    )
    known: dict[uuid.UUID, set[str]] = {}
    folders: set[tuple[uuid.UUID, str]] = set()
    for r in rows:
        known.setdefault(r.org_id, set()).add(str((r.config or {}).get("drive_id") or ""))
        if folder := (r.config or {}).get("drive_folder_id"):
            folders.add((r.org_id, str(folder)))
    added = 0
    for org_id, folder_id in sorted(folders):
        try:
            files = await drive.folder(folder_id, limit=MAX_FOLDER_FILES)
        except gdrive.DriveError as exc:
            log.warning("library_folder_failed", folder_id=folder_id, error=str(exc))
            continue
        for f in files:
            if f.is_folder or not f.readable or f.id in known[org_id]:
                continue
            await _added(session, _drive_item(org_id, f, folder_id, None), None, None)
            known[org_id].add(f.id)
            added += 1
    return added


# ── copies ───────────────────────────────────────────────────


def _mirror(item: LibrarySource, source: DataSource) -> None:
    """What a copy takes from its item: the name, owner and review. Access
    is not here: a change to it goes through `data_sources.set_access`, which
    starts affected conversations afresh and is audited (`set_access`)."""
    source.name = item.name
    source.owner_user_id = item.owner_user_id
    source.owner_group_id = item.owner_group_id
    source.review_every_days = item.review_every_days
    source.reviewed_at = item.reviewed_at
    source.reviewed_by = item.reviewed_by


async def attach(
    session: AsyncSession,
    item: LibrarySource,
    assistant: Assistant,
    *,
    user_id: uuid.UUID,
    ip: str | None,
) -> DataSource:
    """A linked copy of the item on this assistant, queued for indexing."""
    if item.org_id != assistant.org_id:  # pragma: no cover - both come from the caller's org
        raise NotFound("Library item not found", code="library_item_not_found")
    already = await session.scalar(
        select(DataSource.id).where(
            DataSource.assistant_id == assistant.id, DataSource.library_source_id == item.id
        )
    )
    if already is not None:
        raise Conflict("This assistant uses that library item already", code="library_attached")
    config = {k: v for k, v in (item.config or {}).items() if k != "drive_folder_id"}
    source = DataSource(
        assistant_id=assistant.id,
        org_id=assistant.org_id,
        type=item.type,
        uri=item.uri,
        object_key=item.object_key,
        bytes=item.bytes,
        checksum=(item.config or {}).get("checksum"),
        status=DataSourceStatus.pending,
        config=config,
        library_source_id=item.id,
    )
    _mirror(item, source)
    # A new source: nobody has talked to it yet, so its access is set as is.
    source.everyone = item.everyone
    source.group_ids = list(item.group_ids or [])
    session.add(source)
    await session.flush()
    await audit.record(
        session,
        action="data_source.create",
        org_id=assistant.org_id,
        actor_user_id=user_id,
        target_type="data_source",
        target_id=source.id,
        meta={"type": item.type.value, "library_source_id": str(item.id)},
        ip=ip,
    )
    await session.commit()
    await data_sources.queue_ingest(session, source)
    return source


async def sibling_documents(
    session: AsyncSession, source: DataSource, checksum: str
) -> list[Document]:
    """For ingestion's reuse: the current documents of the item's other
    copies with this same content."""
    if source.library_source_id is None:
        return []
    return list(
        await session.scalars(
            select(Document)
            .join(DataSource, DataSource.id == Document.data_source_id)
            .where(
                DataSource.library_source_id == source.library_source_id,
                DataSource.id != source.id,
                Document.checksum == checksum,
                Document.superseded_at.is_(None),
            )
        )
    )


# ── changing ─────────────────────────────────────────────────


async def _log(
    session: AsyncSession,
    item: LibrarySource,
    action: str,
    user_id: uuid.UUID,
    ip: str | None,
    **meta: object,
) -> None:
    await audit.record(
        session,
        action=action,
        org_id=item.org_id,
        actor_user_id=user_id,
        target_type="library_source",
        target_id=item.id,
        meta={"name": item.name, **meta},
        ip=ip,
    )


async def rename(
    session: AsyncSession, item: LibrarySource, name: str, *, user_id: uuid.UUID, ip: str | None
) -> LibrarySource:
    before = item.name
    item.name = name.strip()[:NAME_MAX]
    for copy in await copies_of(session, item.id):
        copy.name = item.name
    await _log(session, item, "library.rename", user_id, ip, before=before)
    await session.commit()
    await session.refresh(item)
    return item


async def set_access(
    session: AsyncSession,
    item: LibrarySource,
    body: SourceAccess,
    *,
    user_id: uuid.UUID,
    ip: str | None,
) -> LibrarySource:
    """Who may read it, for the item and every copy. A copy the ingest scan
    flagged needs the same confirmation as any source to become everyone's:
    asked once, before anything changes, for all of them."""
    wanted = sorted({str(g) for g in body.group_ids})
    if wanted:
        known = {
            str(g)
            for g in await session.scalars(
                select(Group.id).where(
                    Group.org_id == item.org_id, Group.id.in_([uuid.UUID(g) for g in wanted])
                )
            )
        }
        if [g for g in wanted if g not in known]:
            raise BadRequest(
                "Some of those groups aren't in this organisation", code="unknown_group"
            )
    copies = await copies_of(session, item.id)
    if body.everyone and not body.confirm_sensitive:
        flagged = next(
            (
                found
                for c in copies
                if not c.everyone and (found := data_sources.unconfirmed_scan(c))
            ),
            None,
        )
        if flagged is not None:
            raise Conflict(
                f"Everyone could read it, and the scan found that {flagged['reason']}. "
                "Confirm everyone may read it, or keep it to groups.",
                code="sensitive_not_confirmed",
                details={"reason": flagged["reason"], "counts": flagged.get("counts") or {}},
            )
    before = {"everyone": item.everyone, "group_ids": sorted(item.group_ids or [])}
    item.everyone = body.everyone
    item.group_ids = [] if body.everyone else wanted
    await _log(
        session,
        item,
        "library.access",
        user_id,
        ip,
        before=before,
        after={"everyone": item.everyone, "group_ids": item.group_ids},
    )
    await session.commit()
    for copy in copies:
        await data_sources.set_access(session, copy, body, user_id=user_id, ip=ip)
    await session.refresh(item)
    return item


async def set_stewardship(
    session: AsyncSession,
    item: LibrarySource,
    body: SourceStewardship,
    *,
    user_id: uuid.UUID,
    ip: str | None,
) -> LibrarySource:
    await source_reviews.check_owner(session, item.org_id, body)
    if item.review_every_days != body.review_every_days:
        item.review_notified_at = None
    item.owner_user_id = body.owner_user_id
    item.owner_group_id = body.owner_group_id
    item.review_every_days = body.review_every_days
    for copy in await copies_of(session, item.id):
        _mirror(item, copy)
    await _log(
        session,
        item,
        "library.owner_set",
        user_id,
        ip,
        owner_user_id=str(body.owner_user_id) if body.owner_user_id else None,
        owner_group_id=str(body.owner_group_id) if body.owner_group_id else None,
        review_every_days=body.review_every_days,
    )
    await session.commit()
    await session.refresh(item)
    return item


async def mark_reviewed(
    session: AsyncSession,
    item: LibrarySource,
    *,
    user_id: uuid.UUID,
    ip: str | None,
    now: datetime | None = None,
) -> LibrarySource:
    """Checked: the next review is due an interval from now, on every copy too."""
    item.reviewed_at = now or datetime.now(UTC)
    item.reviewed_by = user_id
    item.review_notified_at = None
    for copy in await copies_of(session, item.id):
        _mirror(item, copy)
        copy.review_notified_at = None
    await _log(session, item, "library.reviewed", user_id, ip)
    await session.commit()
    await session.refresh(item)
    return item


async def reindex(
    session: AsyncSession, item: LibrarySource, *, user_id: uuid.UUID, ip: str | None
) -> int:
    """Read it again, everywhere it is used. How many copies were queued."""
    copies = await copies_of(session, item.id)
    for copy in copies:
        await data_sources.reindex(session, copy, user_id=user_id, ip=ip)
    return len(copies)


async def delete(
    session: AsyncSession, item: LibrarySource, *, user_id: uuid.UUID, ip: str | None
) -> None:
    """Refused while an assistant uses it: remove it from them first."""
    copies = await copies_of(session, item.id)
    if copies:
        names = sorted(
            {
                a.name
                for a in await session.scalars(
                    select(Assistant).where(Assistant.id.in_({c.assistant_id for c in copies}))
                )
            }
        )
        raise Conflict(
            f"{', '.join(names)} still use{'s' if len(names) == 1 else ''} it. Remove it from "
            "each assistant's sources first.",
            code="library_item_in_use",
            details={"assistants": names},
        )
    if item.object_key:
        await delete_object(item.object_key)
    await _log(session, item, "library.delete", user_id, ip)
    await session.delete(item)
    await session.commit()


# ── views ────────────────────────────────────────────────────


async def views(
    session: AsyncSession, items: list[LibrarySource], membership: Membership
) -> list[LibraryItemOut]:
    """Each item with its owner's name and where it is used."""
    from app.models.user import User

    ids = [i.id for i in items]
    copies = (
        list(await session.scalars(select(DataSource).where(DataSource.library_source_id.in_(ids))))
        if ids
        else []
    )
    assistants = (
        {
            a.id: a.name
            for a in await session.scalars(
                select(Assistant).where(Assistant.id.in_({c.assistant_id for c in copies}))
            )
        }
        if copies
        else {}
    )
    user_ids = {u for i in items for u in (i.owner_user_id, i.created_by) if u}
    users = (
        {
            u.id: u.name or u.email
            for u in await session.scalars(select(User).where(User.id.in_(user_ids)))
        }
        if user_ids
        else {}
    )
    group_ids = {i.owner_group_id for i in items if i.owner_group_id}
    groups = (
        {g.id: g.name for g in await session.scalars(select(Group).where(Group.id.in_(group_ids)))}
        if group_ids
        else {}
    )
    now = datetime.now(UTC)
    out: list[LibraryItemOut] = []
    for i in items:
        owner = None
        if i.owner_user_id in users:
            owner = SourceOwnerOut(kind="user", id=i.owner_user_id, name=users[i.owner_user_id])
        elif i.owner_group_id in groups:
            owner = SourceOwnerOut(kind="group", id=i.owner_group_id, name=groups[i.owner_group_id])
        due = i.review_due
        out.append(
            LibraryItemOut(
                id=i.id,
                type=i.type,
                name=i.name,
                uri=i.uri,
                bytes=i.bytes,
                everyone=i.everyone,
                group_ids=list(i.group_ids or []),
                owner=owner,
                review_every_days=i.review_every_days,
                reviewed_at=i.reviewed_at,
                review_due=due,
                review_overdue=due is not None and now >= _aware(due),
                created_by_name=users.get(i.created_by) if i.created_by else None,
                created_at=i.created_at,
                used_by=[
                    LibraryUseOut(
                        assistant_id=c.assistant_id,
                        assistant_name=assistants.get(c.assistant_id, ""),
                        data_source_id=c.id,
                        status=c.status,
                        error=c.error,
                    )
                    for c in copies
                    if c.library_source_id == i.id
                ],
                can_edit=await may_manage(session, i, membership),
            )
        )
    return out


async def listing(session: AsyncSession, org_id: uuid.UUID) -> list[LibrarySource]:
    return list(
        await session.scalars(
            select(LibrarySource)
            .where(LibrarySource.org_id == org_id)
            .order_by(LibrarySource.name, LibrarySource.created_at)
        )
    )


# ── reviews ──────────────────────────────────────────────────


async def notify_due(session: AsyncSession, now: datetime | None = None) -> int:
    """Email the owners of library items whose review fell due, once a
    cycle (their copies are told nothing: one email an item)."""
    from app.services import notify

    now = now or datetime.now(UTC)
    told = 0
    rows = await session.scalars(
        select(LibrarySource).where(
            LibrarySource.review_every_days.is_not(None),
            (LibrarySource.owner_user_id.is_not(None))
            | (LibrarySource.owner_group_id.is_not(None)),
        )
    )
    for item in rows:
        due = item.review_due
        if due is None or now < _aware(due):
            continue
        if item.review_notified_at is not None and _aware(item.review_notified_at) >= _aware(due):
            continue
        people = await source_reviews.owner_addresses(session, item)
        if people:
            await notify.library_review_due(item, people, due)
            told += 1
        item.review_notified_at = now
    await session.commit()
    return told


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


__all__ = [
    "DriveAdded",
    "add_drive",
    "add_text",
    "add_upload",
    "add_url",
    "attach",
    "copies_of",
    "delete",
    "get",
    "listing",
    "mark_reviewed",
    "may_manage",
    "notify_due",
    "reindex",
    "rename",
    "set_access",
    "set_stewardship",
    "sibling_documents",
    "views",
    "watch_folders",
]
