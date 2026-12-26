"""Screenshots in chat (Phase 9.6): upload one into a conversation, and
read it back to show it. Sending it is part of posting a message
(`attachment_ids` on `POST /conversations/{id}/messages`).

The image is streamed by the API with the signed-in person's token, not
handed out as a presigned storage link: a link would make the browser
fetch from the store's own address, which only works when the bucket
allows the app's origin."""

from __future__ import annotations

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Response, UploadFile, status

from app.api.deps import (
    ChatConversationStarterCtx,
    ChatReadableConversationCtx,
    CurrentUser,
    SessionDep,
    per_user_limit,
)
from app.api.errors import Conflict
from app.models.conversation import ConversationStatus
from app.schemas.attachment import AttachmentOut
from app.services import attachments as svc

router = APIRouter(tags=["conversations"])

#: Each upload is a write to storage: limited per person, like other uploads.
UPLOADS = per_user_limit("attachments", "rate_limit_heavy")


@router.post(
    "/conversations/{conversation_id}/attachments",
    dependencies=[UPLOADS],
    response_model=AttachmentOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachment(
    ctx: ChatConversationStarterCtx,
    user: CurrentUser,
    session: SessionDep,
    file: Annotated[UploadFile, File()],
) -> AttachmentOut:
    """Attach a screenshot (PNG, JPEG, WebP or GIF, up to 5 MB) or a file
    (PDF, Word, Excel, CSV, text or Markdown, up to 10 MB) to this
    conversation. A file's text is read now, for this conversation only. It
    is sent with the next message that names it. Only the person who
    started the conversation can attach to it."""
    if ctx.conversation.status is ConversationStatus.archived:
        raise Conflict("This conversation is archived", code="conversation_archived")
    # One byte over the larger limit is enough to know it is too large.
    content = await file.read(svc.MAX_FILE_BYTES + 1)
    row = await svc.upload(
        session, ctx.conversation, user_id=user.id, content=content, filename=file.filename or ""
    )
    return AttachmentOut.model_validate(row)


@router.get(
    "/conversations/{conversation_id}/attachments/{attachment_id}/content",
    response_class=Response,
    responses={200: {"content": {"*/*": {}}, "description": "The image or file itself."}},
)
async def attachment_content(
    attachment_id: uuid.UUID, ctx: ChatReadableConversationCtx, session: SessionDep
) -> Response:
    """One of this conversation's screenshots or files, for whoever may read
    the conversation. Served as the type decided from its bytes at upload
    and never sniffed into anything else: an image inline, a file always as
    a download, so nothing in either can run in the app's page."""
    row = await svc.get(session, ctx.conversation, attachment_id)
    content = await svc.read(row)
    disposition = "inline"
    if row.kind == svc.FILE:
        name = row.filename or "file"
        ascii_name = name.encode("ascii", "ignore").decode().replace('"', "") or "file"
        disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"
    return Response(
        content=content,
        media_type=row.content_type,
        headers={
            "Content-Disposition": disposition,
            "X-Content-Type-Options": "nosniff",
            # Private: it is one person's conversation, never for a shared cache.
            "Cache-Control": f"private, max-age={svc.CACHE_SECONDS}",
        },
    )
