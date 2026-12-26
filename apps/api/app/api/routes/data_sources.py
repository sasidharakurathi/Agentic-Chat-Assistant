from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, Query, UploadFile, status

from app.api.deps import (
    ActiveMembership,
    AssistantCtx,
    ChatAssistantCtx,
    ClientIP,
    EditableAssistantCtx,
    PageQuery,
    SessionDep,
    per_user_limit,
)
from app.api.errors import Conflict, Forbidden
from app.models.rag import DataSource, DataSourceStatus
from app.rag import gdrive
from app.rag import progress as ingest_progress
from app.schemas.common import Message, Page
from app.schemas.data_source import (
    ContentUrl,
    CreateDriveSources,
    CreateUrlSource,
    DataSourceCreate,
    DataSourceSummary,
    DriveAddOut,
    DriveStatusOut,
    SourceAccess,
    SourceStewardOut,
    SourceStewardship,
)
from app.services import data_sources as svc
from app.services import drive_sources, source_reviews

router = APIRouter(tags=["data-sources"])


def _not_a_copy(source: DataSource) -> None:
    """A library copy's access and owner are the library item's."""
    if source.library_source_id is not None:
        raise Conflict(
            "This source comes from the knowledge library: change who may read it, and who "
            "owns it, in the library.",
            code="library_copy",
        )


#: Reaches other systems or starts a job: limited per caller (task 5.8).
HEAVY = per_user_limit("heavy", "rate_limit_heavy")


@router.get("/assistants/{assistant_id}/data-sources", response_model=Page[DataSourceSummary])
async def list_data_sources(
    ctx: AssistantCtx, session: SessionDep, page: PageQuery
) -> Page[DataSourceSummary]:
    rows = await svc.page_for_assistant(
        session, ctx.assistant.id, limit=page.limit, cursor=page.cursor
    )
    # One grouped query for every row's counts, not two per row.
    counts = await svc.counts_for(session, ctx.assistant.id)
    # Live progress for the ones still being indexed (plan §5.1 step 7).
    live = await ingest_progress.read(
        [r.id for r in rows.items if r.status == DataSourceStatus.processing]
    )
    names = await source_reviews.names_for(session, rows.items)
    return Page(
        items=[svc.to_summary(r, counts.get(r.id), live.get(r.id), names) for r in rows.items],
        next_cursor=rows.next_cursor,
    )


@router.post(
    "/assistants/{assistant_id}/data-sources",
    dependencies=[HEAVY],
    response_model=DataSourceSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_data_source(
    body: DataSourceCreate,
    ctx: EditableAssistantCtx,
    session: SessionDep,
    ip: ClientIP,
) -> DataSourceSummary:
    if isinstance(body, CreateUrlSource):
        source = await svc.create_url(
            session,
            assistant=ctx.assistant,
            name=body.name,
            url=body.url,
            user_id=ctx.membership.user_id,
            ip=ip,
        )
    else:
        source = await svc.create_text(
            session,
            assistant=ctx.assistant,
            name=body.name,
            text=body.text,
            user_id=ctx.membership.user_id,
            ip=ip,
        )
    return DataSourceSummary.model_validate(source)


@router.get("/google-drive", response_model=DriveStatusOut)
async def google_drive_status(m: ActiveMembership) -> DriveStatusOut:
    """Whether Google Drive is set up on this server, and the service
    account's address to share files and folders with."""
    return DriveStatusOut(enabled=gdrive.enabled(), account=gdrive.account_email())


@router.post(
    "/assistants/{assistant_id}/data-sources/google-drive",
    dependencies=[HEAVY],
    response_model=DriveAddOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_drive_sources(
    body: CreateDriveSources, ctx: EditableAssistantCtx, session: SessionDep, ip: ClientIP
) -> DriveAddOut:
    """A Google Drive file, or every readable file in a folder, as sources
    kept in sync with Drive (`services.drive_sources`). The file or folder
    must be shared with the service account. Audited, one entry a file."""
    added = await drive_sources.add(
        session, assistant=ctx.assistant, link=body.link, user_id=ctx.membership.user_id, ip=ip
    )
    return DriveAddOut(
        sources=[DataSourceSummary.model_validate(s) for s in added.sources],
        skipped=added.skipped,
        already=added.already,
    )


@router.post(
    "/assistants/{assistant_id}/data-sources/upload",
    dependencies=[HEAVY],
    response_model=DataSourceSummary,
    status_code=status.HTTP_201_CREATED,
)
async def upload_data_source(
    ctx: EditableAssistantCtx,
    session: SessionDep,
    ip: ClientIP,
    file: Annotated[UploadFile, File()],
    name: Annotated[str | None, Form()] = None,
) -> DataSourceSummary:
    content = await file.read()
    source = await svc.create_upload(
        session,
        assistant=ctx.assistant,
        filename=name or file.filename or "upload",
        content=content,
        content_type=file.content_type or "application/octet-stream",
        user_id=ctx.membership.user_id,
        ip=ip,
    )
    return DataSourceSummary.model_validate(source)


@router.get(
    "/assistants/{assistant_id}/data-sources/{data_source_id}",
    response_model=DataSourceSummary,
)
async def get_data_source(
    ctx: AssistantCtx, session: SessionDep, data_source_id: uuid.UUID
) -> DataSourceSummary:
    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    counts = await svc.counts_for(session, ctx.assistant.id)
    names = await source_reviews.names_for(session, [source])
    return svc.to_summary(source, counts.get(source.id), names=names)


@router.get(
    "/assistants/{assistant_id}/data-sources/{data_source_id}/content-url",
    response_model=ContentUrl,
)
async def data_source_content_url(
    ctx: ChatAssistantCtx, session: SessionDep, data_source_id: uuid.UUID
) -> ContentUrl:
    """A short-lived link to the original file, for citation deep links.

    Tenant scoping is the important part: ``svc.get`` filters by
    ``ctx.assistant.id``, and ``AssistantCtx`` has already 404'd if the caller
    isn't a member of the assistant's org — so there's no path from "I know a
    data source id" to "I can mint a URL for another tenant's object".
    """
    from app.api.errors import NotFound
    from app.models.rag import DataSourceStatus
    from app.services import knowledge_access

    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    # Only a source the caller may read, and nothing the scan is holding
    # back except to its editors (Phase 9.9): not-found, as for any other.
    allowed = await knowledge_access.readable_ids(session, ctx.assistant, ctx.membership)
    if allowed is not None and (source.id not in allowed or source.status is DataSourceStatus.held):
        raise NotFound("Data source not found")
    return await svc.content_url(source)


@router.post(
    "/assistants/{assistant_id}/data-sources/{data_source_id}:reindex",
    dependencies=[HEAVY],
    response_model=DataSourceSummary,
)
async def reindex_data_source(
    ctx: EditableAssistantCtx, session: SessionDep, ip: ClientIP, data_source_id: uuid.UUID
) -> DataSourceSummary:
    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    source = await svc.reindex(session, source, user_id=ctx.membership.user_id, ip=ip)
    return DataSourceSummary.model_validate(source)


@router.put(
    "/assistants/{assistant_id}/data-sources/{data_source_id}/access",
    response_model=DataSourceSummary,
)
async def set_source_access(
    body: SourceAccess,
    ctx: EditableAssistantCtx,
    session: SessionDep,
    ip: ClientIP,
    data_source_id: uuid.UUID,
) -> DataSourceSummary:
    """Who may read it (Phase 9.4): everyone, or groups; audited. A library
    copy's is the library item's, changed there."""
    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    _not_a_copy(source)
    source = await svc.set_access(session, source, body, user_id=ctx.membership.user_id, ip=ip)
    return DataSourceSummary.model_validate(source)


@router.get("/assistants/{assistant_id}/source-stewards", response_model=list[SourceStewardOut])
async def source_stewards(
    ctx: ChatAssistantCtx,
    session: SessionDep,
    ids: Annotated[list[uuid.UUID] | None, Query(max_length=50)] = None,
) -> list[SourceStewardOut]:
    """Who owns each cited source and when it was last reviewed, for an
    answer's Sources list. Employees too, and only sources the caller may
    read: one they can't is left out, as if it had no owner. None asked
    for, none given."""
    if not ids:
        return []
    from sqlalchemy import select

    from app.models.rag import DataSource
    from app.services import knowledge_access

    allowed = await knowledge_access.readable_ids(session, ctx.assistant, ctx.membership)
    rows = list(
        await session.scalars(
            select(DataSource).where(
                DataSource.assistant_id == ctx.assistant.id, DataSource.id.in_(ids)
            )
        )
    )
    rows = [r for r in rows if allowed is None or r.id in allowed]
    names = await source_reviews.names_for(session, rows)
    return [
        SourceStewardOut(
            id=r.id,
            owner=names.owners.get(r.id),
            reviewed_at=r.reviewed_at,
            review_due=r.review_due,
            review_overdue=r.review_overdue,
        )
        for r in rows
    ]


@router.put(
    "/assistants/{assistant_id}/data-sources/{data_source_id}/stewardship",
    response_model=DataSourceSummary,
)
async def set_source_stewardship(
    body: SourceStewardship,
    ctx: EditableAssistantCtx,
    session: SessionDep,
    ip: ClientIP,
    data_source_id: uuid.UUID,
) -> DataSourceSummary:
    """Its owner (a member or a group) and how often it is reviewed; audited.
    A library copy's are the library item's, changed there."""
    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    _not_a_copy(source)
    source = await source_reviews.set_stewardship(
        session, source, body, user_id=ctx.membership.user_id, ip=ip
    )
    names = await source_reviews.names_for(session, [source])
    return svc.to_summary(source, names=names)


@router.post(
    "/assistants/{assistant_id}/data-sources/{data_source_id}:reviewed",
    response_model=DataSourceSummary,
)
async def mark_source_reviewed(
    ctx: ChatAssistantCtx, session: SessionDep, ip: ClientIP, data_source_id: uuid.UUID
) -> DataSourceSummary:
    """Its content was checked, which starts the next review cycle: by its
    owner, a member of its owning group, or one of the assistant's editors
    (an owner may be an Employee, so this is a Chat route)."""
    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    if source.library_source_id is not None:
        # A library copy: reviewed on its item, and every copy with it.
        from app.services import library

        item = await library.get(session, ctx.assistant.org_id, source.library_source_id)
        manages = await library.may_manage(session, item, ctx.membership)
        if not await source_reviews.may_review(
            session, source, ctx.membership.user_id, can_edit=manages
        ):
            raise Forbidden(
                "Only the item's owner, its owning group, whoever added it or an admin can "
                "mark a library item reviewed.",
                code="not_source_owner",
            )
        await library.mark_reviewed(session, item, user_id=ctx.membership.user_id, ip=ip)
        await session.refresh(source)
    else:
        source = await source_reviews.mark_reviewed(
            session, source, user_id=ctx.membership.user_id, can_edit=ctx.can_edit, ip=ip
        )
    names = await source_reviews.names_for(session, [source])
    return svc.to_summary(source, names=names)


@router.post(
    "/assistants/{assistant_id}/data-sources/{data_source_id}:confirm-everyone",
    dependencies=[HEAVY],
    response_model=DataSourceSummary,
)
async def confirm_source_for_everyone(
    ctx: EditableAssistantCtx, session: SessionDep, ip: ClientIP, data_source_id: uuid.UUID
) -> DataSourceSummary:
    """Index a source the scan held back, for everyone (Phase 9.4): what it
    found is recorded in the audit log with who confirmed it."""
    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    source = await svc.confirm_everyone(session, source, user_id=ctx.membership.user_id, ip=ip)
    return DataSourceSummary.model_validate(source)


@router.delete(
    "/assistants/{assistant_id}/data-sources/{data_source_id}",
    response_model=Message,
)
async def delete_data_source(
    ctx: EditableAssistantCtx, session: SessionDep, ip: ClientIP, data_source_id: uuid.UUID
) -> Message:
    source = await svc.get(session, assistant_id=ctx.assistant.id, data_source_id=data_source_id)
    await svc.delete(session, source, user_id=ctx.membership.user_id, ip=ip)
    return Message(message="deleted")


__all__ = ["router"]
