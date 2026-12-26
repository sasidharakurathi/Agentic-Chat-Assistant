"""Questions the knowledge couldn't answer, put to a person who can.

A builder sends a question (often one from the review queue: an answer
someone gave a thumbs down because the assistant didn't know) to a member
or a group, usually a source's owner. They see it on "Questions for you"
and, by email, write the answer. It becomes a text source on the assistant,
owned by whoever answered, reviewed every six months. Like any change to
the knowledge, it reaches Chat only through the next approved version, where
the approval card's knowledge diff and impact preview show it.

A question they can't answer is declined with a reason the builder sees.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import BadRequest, Conflict, Forbidden, NotFound
from app.models.assistant import Assistant
from app.models.group import Group, GroupMember
from app.models.knowledge_request import KnowledgeRequest, KnowledgeRequestStatus
from app.models.membership import Membership
from app.models.user import User
from app.schemas.data_source import SourceStewardship
from app.schemas.knowledge_request import KnowledgeRequestIn, KnowledgeRequestOut
from app.services import audit, data_sources, source_reviews

#: An answer's source is reviewed this often: what someone knew today.
ANSWER_REVIEW_DAYS = 182
NAME_CHARS = 120


async def ask(
    session: AsyncSession,
    assistant: Assistant,
    body: KnowledgeRequestIn,
    *,
    actor_id: uuid.UUID,
    ip: str | None,
) -> KnowledgeRequest:
    """Put a question to a member or a group; they are emailed."""
    from app.services import notify

    await source_reviews.check_owner(
        session,
        assistant.org_id,
        SourceStewardship(owner_user_id=body.asked_user_id, owner_group_id=body.asked_group_id),
    )
    request = KnowledgeRequest(
        org_id=assistant.org_id,
        assistant_id=assistant.id,
        message_id=body.message_id,
        question=body.question.strip(),
        note=body.note.strip(),
        asked_user_id=body.asked_user_id,
        asked_group_id=body.asked_group_id,
        asked_by=actor_id,
        status=KnowledgeRequestStatus.open,
    )
    session.add(request)
    await session.flush()
    await audit.record(
        session,
        action="knowledge_request.ask",
        org_id=assistant.org_id,
        actor_user_id=actor_id,
        target_type="knowledge_request",
        target_id=request.id,
        meta={"assistant_id": str(assistant.id)},
        ip=ip,
    )
    await session.commit()
    await notify.knowledge_request(session, assistant, request)
    return request


async def _my_groups(session: AsyncSession, user_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        await session.scalars(select(GroupMember.group_id).where(GroupMember.user_id == user_id))
    )


async def addressed_to(
    session: AsyncSession, request: KnowledgeRequest, user_id: uuid.UUID
) -> bool:
    if request.asked_user_id == user_id:
        return True
    return request.asked_group_id is not None and request.asked_group_id in await _my_groups(
        session, user_id
    )


async def mine(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
) -> list[KnowledgeRequest]:
    """The open questions put to this person, or to a group they are in."""
    groups = await _my_groups(session, user_id)
    rows = await session.scalars(
        select(KnowledgeRequest)
        .where(
            KnowledgeRequest.org_id == org_id,
            KnowledgeRequest.status == KnowledgeRequestStatus.open,
            or_(
                KnowledgeRequest.asked_user_id == user_id,
                KnowledgeRequest.asked_group_id.in_(groups),
            ),
        )
        .order_by(KnowledgeRequest.created_at)
    )
    return list(rows)


async def for_assistant(session: AsyncSession, assistant_id: uuid.UUID) -> list[KnowledgeRequest]:
    rows = await session.scalars(
        select(KnowledgeRequest)
        .where(KnowledgeRequest.assistant_id == assistant_id)
        .order_by(KnowledgeRequest.created_at.desc())
    )
    return list(rows)


async def addressed(
    session: AsyncSession, request_id: uuid.UUID, user_id: uuid.UUID
) -> KnowledgeRequest:
    """The question, for someone in its organisation. Named by its id, the
    organisation comes from the question, not a header: someone outside it
    is told it doesn't exist."""
    from app.db.tenancy import bind_org
    from app.security.access import member_of

    request = await session.get(KnowledgeRequest, request_id)
    if request is None:
        raise NotFound("Question not found", code="knowledge_request_not_found")
    await member_of(session, request.org_id, user_id, missing="Question not found", chat=True)
    bind_org(session, request.org_id)
    return request


async def _open_for(session: AsyncSession, request: KnowledgeRequest, user_id: uuid.UUID) -> None:
    if not await addressed_to(session, request, user_id):
        raise Forbidden("This question was put to someone else.", code="not_asked")
    if request.status is not KnowledgeRequestStatus.open:
        raise Conflict(
            "This question has been dealt with already.", code="knowledge_request_closed"
        )


async def answer(
    session: AsyncSession,
    request: KnowledgeRequest,
    text: str,
    *,
    user_id: uuid.UUID,
    ip: str | None,
) -> KnowledgeRequest:
    """The answer becomes a source on the assistant, owned by whoever
    answered; it is indexed now and reaches Chat with the next approved
    version."""
    await _open_for(session, request, user_id)
    assistant = await session.get(Assistant, request.assistant_id)
    if assistant is None:  # pragma: no cover - deleted with its requests
        raise NotFound("The assistant was deleted")
    body = text.strip()
    if not body:
        raise BadRequest("Write the answer", code="answer_required")
    request_id = request.id
    source = await data_sources.create_text(
        session,
        assistant=assistant,
        name=_source_name(request.question),
        text=f"Question: {request.question}\n\nAnswer: {body}",
        user_id=user_id,
        ip=ip,
    )
    source.owner_user_id = user_id
    source.review_every_days = ANSWER_REVIEW_DAYS
    request = await session.get(KnowledgeRequest, request_id, populate_existing=True) or request
    request.status = KnowledgeRequestStatus.answered
    request.answer_source_id = source.id
    request.answered_by = user_id
    request.answered_at = datetime.now(UTC)
    await audit.record(
        session,
        action="knowledge_request.answer",
        org_id=request.org_id,
        actor_user_id=user_id,
        target_type="knowledge_request",
        target_id=request.id,
        meta={"data_source_id": str(source.id)},
        ip=ip,
    )
    await session.commit()
    await session.refresh(request)
    return request


def _source_name(question: str) -> str:
    """ "Answer: How long do refunds take?", cut at a word."""
    text = " ".join(question.split())
    name = f"Answer: {text}"
    if len(name) <= NAME_CHARS:
        return name
    return name[:NAME_CHARS].rsplit(" ", 1)[0] + "…"


async def decline(
    session: AsyncSession,
    request: KnowledgeRequest,
    reason: str,
    *,
    user_id: uuid.UUID,
    ip: str | None,
) -> KnowledgeRequest:
    await _open_for(session, request, user_id)
    request.status = KnowledgeRequestStatus.declined
    request.declined_reason = reason.strip()
    request.answered_by = user_id
    request.answered_at = datetime.now(UTC)
    await audit.record(
        session,
        action="knowledge_request.decline",
        org_id=request.org_id,
        actor_user_id=user_id,
        target_type="knowledge_request",
        target_id=request.id,
        meta={},
        ip=ip,
    )
    await session.commit()
    await session.refresh(request)
    return request


async def views(
    session: AsyncSession, requests: Iterable[KnowledgeRequest]
) -> list[KnowledgeRequestOut]:
    """With names: who was asked, who asked, who answered, which assistant."""
    rows = list(requests)
    user_ids = {
        u for r in rows for u in (r.asked_user_id, r.asked_by, r.answered_by) if u is not None
    }
    group_ids = {r.asked_group_id for r in rows if r.asked_group_id}
    assistant_ids = {r.assistant_id for r in rows}
    users = (
        {
            u.id: u.name or u.email
            for u in await session.scalars(select(User).where(User.id.in_(user_ids)))
        }
        if user_ids
        else {}
    )
    groups = (
        {g.id: g.name for g in await session.scalars(select(Group).where(Group.id.in_(group_ids)))}
        if group_ids
        else {}
    )
    names = (
        {
            a.id: a.name
            for a in await session.scalars(select(Assistant).where(Assistant.id.in_(assistant_ids)))
        }
        if assistant_ids
        else {}
    )
    out = []
    for r in rows:
        kind = "user" if r.asked_user_id else "group" if r.asked_group_id else None
        out.append(
            KnowledgeRequestOut(
                id=r.id,
                assistant_id=r.assistant_id,
                assistant_name=names.get(r.assistant_id, ""),
                question=r.question,
                note=r.note,
                asked_kind=kind,
                asked_name=users.get(r.asked_user_id)
                if r.asked_user_id
                else groups.get(r.asked_group_id)
                if r.asked_group_id
                else None,
                asked_by_name=users.get(r.asked_by) if r.asked_by else None,
                status=r.status.value,
                answer_source_id=r.answer_source_id,
                answered_by_name=users.get(r.answered_by) if r.answered_by else None,
                answered_at=r.answered_at,
                declined_reason=r.declined_reason,
                created_at=r.created_at,
            )
        )
    return out


async def people(session: AsyncSession, request: KnowledgeRequest) -> list[User]:
    """Who to email: the member asked, or the group's active members."""
    if request.asked_user_id is not None:
        ids = [request.asked_user_id]
    elif request.asked_group_id is not None:
        ids = list(
            await session.scalars(
                select(GroupMember.user_id).where(GroupMember.group_id == request.asked_group_id)
            )
        )
    else:
        return []
    rows = await session.scalars(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(
            User.id.in_(ids),
            Membership.org_id == request.org_id,
            Membership.deactivated_at.is_(None),
        )
    )
    return list(rows)


__all__ = [
    "ANSWER_REVIEW_DAYS",
    "addressed",
    "addressed_to",
    "answer",
    "ask",
    "decline",
    "for_assistant",
    "mine",
    "people",
    "views",
]
