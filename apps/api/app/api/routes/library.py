"""The organisation's knowledge library (`services.library`): documents kept
once and used by many assistants, each through a linked copy. Builders see
it, add to it and attach items to the assistants they edit; whoever added
an item, its owner and admins change or delete it."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, Response, UploadFile, status

from app.api.deps import (
    ActiveMembership,
    ClientIP,
    CurrentUser,
    EditableAssistantCtx,
    SessionDep,
    per_user_limit,
)
from app.api.errors import NotFound
from app.db.tenancy import bind_org
from app.models.library import LibrarySource
from app.models.membership import Membership
from app.models.user import User
from app.schemas.data_source import (
    CreateDriveSources,
    CreateUrlSource,
    DataSourceSummary,
    SourceAccess,
    SourceStewardship,
)
from app.schemas.library import (
    LibraryDriveOut,
    LibraryItemIn,
    LibraryItemOut,
    LibraryReindexOut,
    LibraryRename,
)
from app.security.access import member_of
from app.services import library as svc

router = APIRouter(tags=["library"])

#: Reaches other systems or starts jobs: limited per caller, like sources.
HEAVY = per_user_limit("heavy", "rate_limit_heavy")


async def _addressed(
    session: SessionDep, library_item_id: uuid.UUID, user: User
) -> tuple[LibrarySource, Membership]:
    """The item and the caller's membership of its organisation. Named by
    its id, the organisation comes from the item: someone outside it is told
    it doesn't exist, whatever org they name."""
    item = await session.get(LibrarySource, library_item_id)
    if item is None:
        raise NotFound("Library item not found", code="library_item_not_found")
    membership = await member_of(session, item.org_id, user.id, missing="Library item not found")
    bind_org(session, item.org_id)
    return item, membership


async def _one(session: SessionDep, item: LibrarySource, m: Membership) -> LibraryItemOut:
    await session.refresh(item)
    (out,) = await svc.views(session, [item], m)
    return out


async def _managed(
    session: SessionDep, library_item_id: uuid.UUID, user: User
) -> tuple[LibrarySource, Membership]:
    item, m = await _addressed(session, library_item_id, user)
    if not await svc.may_manage(session, item, m):
        from app.api.errors import Forbidden

        raise Forbidden(
            "Only whoever added it, its owner and admins can change this library item",
            code="not_library_manager",
        )
    return item, m


@router.get("/library", response_model=list[LibraryItemOut])
async def list_library(m: ActiveMembership, session: SessionDep) -> list[LibraryItemOut]:
    """Every item, with where each is used and how its copies stand."""
    return await svc.views(session, await svc.listing(session, m.org_id), m)


@router.post("/library", response_model=LibraryItemOut, status_code=status.HTTP_201_CREATED)
async def add_library_item(
    body: LibraryItemIn, m: ActiveMembership, session: SessionDep, ip: ClientIP
) -> LibraryItemOut:
    """A web page or pasted text, kept once for every assistant that uses it.
    Audited."""
    if isinstance(body, CreateUrlSource):
        item = await svc.add_url(
            session, m.org_id, name=body.name, url=body.url, user_id=m.user_id, ip=ip
        )
    else:
        item = await svc.add_text(
            session, m.org_id, name=body.name, text=body.text, user_id=m.user_id, ip=ip
        )
    (out,) = await svc.views(session, [item], m)
    return out


@router.post(
    "/library/upload",
    dependencies=[HEAVY],
    response_model=LibraryItemOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_library_item(
    m: ActiveMembership,
    session: SessionDep,
    ip: ClientIP,
    file: Annotated[UploadFile, File()],
    name: Annotated[str | None, Form()] = None,
) -> LibraryItemOut:
    """A file (PDF, Word, Markdown, HTML or text, up to 50 MB) for the library."""
    content = await file.read(svc.MAX_UPLOAD_BYTES + 1)
    item = await svc.add_upload(
        session,
        m.org_id,
        filename=(name or file.filename or "upload").strip(),
        content=content,
        content_type=file.content_type or "application/octet-stream",
        user_id=m.user_id,
        ip=ip,
    )
    (out,) = await svc.views(session, [item], m)
    return out


@router.post(
    "/library/google-drive",
    dependencies=[HEAVY],
    response_model=LibraryDriveOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_library_drive(
    body: CreateDriveSources, m: ActiveMembership, session: SessionDep, ip: ClientIP
) -> LibraryDriveOut:
    """A Google Drive file, or each readable file in a folder (watched for new
    ones), as library items. It must be shared with the service account."""
    added = await svc.add_drive(session, m.org_id, link=body.link, user_id=m.user_id, ip=ip)
    return LibraryDriveOut(
        items=await svc.views(session, added.items, m),
        skipped=added.skipped,
        already=added.already,
    )


@router.get("/library/{library_item_id}", response_model=LibraryItemOut)
async def get_library_item(
    library_item_id: uuid.UUID, user: CurrentUser, session: SessionDep
) -> LibraryItemOut:
    item, m = await _addressed(session, library_item_id, user)
    return await _one(session, item, m)


@router.patch("/library/{library_item_id}", response_model=LibraryItemOut)
async def rename_library_item(
    library_item_id: uuid.UUID,
    body: LibraryRename,
    user: CurrentUser,
    session: SessionDep,
    ip: ClientIP,
) -> LibraryItemOut:
    """Rename it, and every copy with it."""
    item, m = await _managed(session, library_item_id, user)
    await svc.rename(session, item, body.name, user_id=m.user_id, ip=ip)
    return await _one(session, item, m)


@router.put("/library/{library_item_id}/access", response_model=LibraryItemOut)
async def set_library_access(
    library_item_id: uuid.UUID,
    body: SourceAccess,
    user: CurrentUser,
    session: SessionDep,
    ip: ClientIP,
) -> LibraryItemOut:
    """Who may read it, on every copy: the assistants that use it follow."""
    item, m = await _managed(session, library_item_id, user)
    await svc.set_access(session, item, body, user_id=m.user_id, ip=ip)
    return await _one(session, item, m)


@router.put("/library/{library_item_id}/stewardship", response_model=LibraryItemOut)
async def set_library_stewardship(
    library_item_id: uuid.UUID,
    body: SourceStewardship,
    user: CurrentUser,
    session: SessionDep,
    ip: ClientIP,
) -> LibraryItemOut:
    """Its owner and review interval, for every copy too."""
    item, m = await _managed(session, library_item_id, user)
    await svc.set_stewardship(session, item, body, user_id=m.user_id, ip=ip)
    return await _one(session, item, m)


@router.post("/library/{library_item_id}:reviewed", response_model=LibraryItemOut)
async def mark_library_reviewed(
    library_item_id: uuid.UUID, user: CurrentUser, session: SessionDep, ip: ClientIP
) -> LibraryItemOut:
    """Its content was checked: the next review is an interval from now."""
    item, m = await _managed(session, library_item_id, user)
    await svc.mark_reviewed(session, item, user_id=m.user_id, ip=ip)
    return await _one(session, item, m)


@router.post(
    "/library/{library_item_id}:reindex", dependencies=[HEAVY], response_model=LibraryReindexOut
)
async def reindex_library_item(
    library_item_id: uuid.UUID, user: CurrentUser, session: SessionDep, ip: ClientIP
) -> LibraryReindexOut:
    """Read it again in every assistant that uses it. Each new copy reaches
    Chat with that assistant's next approved version."""
    item, m = await _managed(session, library_item_id, user)
    return LibraryReindexOut(queued=await svc.reindex(session, item, user_id=m.user_id, ip=ip))


@router.delete("/library/{library_item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_library_item(
    library_item_id: uuid.UUID, user: CurrentUser, session: SessionDep, ip: ClientIP
) -> Response:
    """Refused while an assistant uses it."""
    item, m = await _managed(session, library_item_id, user)
    await svc.delete(session, item, user_id=m.user_id, ip=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/assistants/{assistant_id}/library/{library_item_id}",
    response_model=DataSourceSummary,
    status_code=status.HTTP_201_CREATED,
)
async def attach_library_item(
    library_item_id: uuid.UUID, ctx: EditableAssistantCtx, session: SessionDep, ip: ClientIP
) -> DataSourceSummary:
    """Use a library item on this assistant: a linked copy, indexed into it,
    reaching Chat with its next approved version."""
    item = await svc.get(session, ctx.assistant.org_id, library_item_id)
    source = await svc.attach(session, item, ctx.assistant, user_id=ctx.membership.user_id, ip=ip)
    return DataSourceSummary.model_validate(source)


__all__ = ["router"]
