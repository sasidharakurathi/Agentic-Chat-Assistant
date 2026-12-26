"""Questions put to a person who can answer them (`services.knowledge_requests`):
asked by an assistant's editors, answered on "Questions for you" by the
member asked or anyone in the group asked (Employees too)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from app.api.deps import (
    ChatMembership,
    ClientIP,
    CurrentUser,
    EditableAssistantCtx,
    SessionDep,
)
from app.schemas.knowledge_request import (
    KnowledgeAnswerIn,
    KnowledgeDeclineIn,
    KnowledgeRequestIn,
    KnowledgeRequestOut,
)
from app.services import knowledge_requests as svc

router = APIRouter(tags=["knowledge-requests"])


@router.post(
    "/assistants/{assistant_id}/knowledge-requests",
    response_model=KnowledgeRequestOut,
    status_code=status.HTTP_201_CREATED,
)
async def ask(
    body: KnowledgeRequestIn, ctx: EditableAssistantCtx, session: SessionDep, ip: ClientIP
) -> KnowledgeRequestOut:
    """Put a question the assistant couldn't answer to a member or a group;
    they are emailed. Audited."""
    request = await svc.ask(session, ctx.assistant, body, actor_id=ctx.membership.user_id, ip=ip)
    (out,) = await svc.views(session, [request])
    return out


@router.get(
    "/assistants/{assistant_id}/knowledge-requests", response_model=list[KnowledgeRequestOut]
)
async def for_assistant(
    ctx: EditableAssistantCtx, session: SessionDep
) -> list[KnowledgeRequestOut]:
    """Every question put to someone for this assistant, newest first."""
    return await svc.views(session, await svc.for_assistant(session, ctx.assistant.id))


@router.get("/knowledge-requests", response_model=list[KnowledgeRequestOut])
async def mine(m: ChatMembership, session: SessionDep) -> list[KnowledgeRequestOut]:
    """The open questions put to you, or to a group you are in."""
    return await svc.views(session, await svc.mine(session, m.org_id, m.user_id))


@router.post("/knowledge-requests/{request_id}:answer", response_model=KnowledgeRequestOut)
async def answer(
    request_id: uuid.UUID,
    body: KnowledgeAnswerIn,
    user: CurrentUser,
    session: SessionDep,
    ip: ClientIP,
) -> KnowledgeRequestOut:
    """Answer it: the answer becomes a source you own on the assistant,
    and reaches Chat with its next approved version. The question names its
    organisation; someone outside it is told it doesn't exist."""
    request = await svc.addressed(session, request_id, user.id)
    request = await svc.answer(session, request, body.text, user_id=user.id, ip=ip)
    (out,) = await svc.views(session, [request])
    return out


@router.post("/knowledge-requests/{request_id}:decline", response_model=KnowledgeRequestOut)
async def decline(
    request_id: uuid.UUID,
    body: KnowledgeDeclineIn,
    user: CurrentUser,
    session: SessionDep,
    ip: ClientIP,
) -> KnowledgeRequestOut:
    """Not yours to answer, and why: the builder sees the reason."""
    request = await svc.addressed(session, request_id, user.id)
    request = await svc.decline(session, request, body.reason, user_id=user.id, ip=ip)
    (out,) = await svc.views(session, [request])
    return out


__all__ = ["router"]
