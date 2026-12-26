"""Who owns a knowledge source, and keeping its content checked.

Out-of-date knowledge is the commonest complaint about internal assistants:
the handbook changed and nobody told the assistant. A source can have an
owner (a member, or a group, never both) and a review interval. A review is
due that many days after the last one, or after the last index if it was
never reviewed. The owner, a member of the owning group, or anyone who can
edit the assistant marks it reviewed, which starts the next cycle. Past its
due date the Sources list shows it in ochre, citations say when it was last
checked, and the daily sweep emails the owner once a cycle.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import BadRequest, Forbidden
from app.logging import get_logger
from app.models.group import Group, GroupMember
from app.models.membership import Membership
from app.models.rag import DataSource
from app.models.user import User
from app.schemas.data_source import SourceOwnerOut, SourceStewardship
from app.services import audit

log = get_logger(__name__)


class Owned(Protocol):
    """Something with an owner: a source, or a library item."""

    org_id: uuid.UUID
    owner_user_id: uuid.UUID | None
    owner_group_id: uuid.UUID | None


@dataclass
class Names:
    """Display names for a page of sources: owner and last reviewer."""

    owners: dict[uuid.UUID, SourceOwnerOut]
    reviewers: dict[uuid.UUID, str]


async def names_for(session: AsyncSession, sources: Iterable[DataSource]) -> Names:
    """Two queries for a whole page, not two per row."""
    rows = list(sources)
    user_ids = {s.owner_user_id for s in rows if s.owner_user_id} | {
        s.reviewed_by for s in rows if s.reviewed_by
    }
    group_ids = {s.owner_group_id for s in rows if s.owner_group_id}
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
    owners: dict[uuid.UUID, SourceOwnerOut] = {}
    reviewers: dict[uuid.UUID, str] = {}
    for s in rows:
        if s.owner_user_id in users:
            owners[s.id] = SourceOwnerOut(
                kind="user", id=s.owner_user_id, name=users[s.owner_user_id]
            )
        elif s.owner_group_id in groups:
            owners[s.id] = SourceOwnerOut(
                kind="group", id=s.owner_group_id, name=groups[s.owner_group_id]
            )
        if s.reviewed_by in users:
            reviewers[s.id] = users[s.reviewed_by]
    return Names(owners, reviewers)


async def check_owner(session: AsyncSession, org_id: uuid.UUID, body: SourceStewardship) -> None:
    if body.owner_user_id is not None:
        member = await session.scalar(
            select(Membership).where(
                Membership.org_id == org_id, Membership.user_id == body.owner_user_id
            )
        )
        if member is None or not member.active:
            raise BadRequest("The owner must be an active member of this organisation.")
    if body.owner_group_id is not None:
        group = await session.get(Group, body.owner_group_id)
        if group is None or group.org_id != org_id:
            raise BadRequest("The owning group must be one of this organisation's groups.")


async def set_stewardship(
    session: AsyncSession,
    source: DataSource,
    body: SourceStewardship,
    *,
    user_id: uuid.UUID,
    ip: str | None,
) -> DataSource:
    """Its owner and review interval, audited. A new interval starts a fresh
    cycle for the sweep's email."""
    await check_owner(session, source.org_id, body)
    before = {
        "owner_user_id": str(source.owner_user_id) if source.owner_user_id else None,
        "owner_group_id": str(source.owner_group_id) if source.owner_group_id else None,
        "review_every_days": source.review_every_days,
    }
    source.owner_user_id = body.owner_user_id
    source.owner_group_id = body.owner_group_id
    if source.review_every_days != body.review_every_days:
        source.review_notified_at = None
    source.review_every_days = body.review_every_days
    after = {
        "owner_user_id": str(body.owner_user_id) if body.owner_user_id else None,
        "owner_group_id": str(body.owner_group_id) if body.owner_group_id else None,
        "review_every_days": body.review_every_days,
    }
    if after != before:
        await audit.record(
            session,
            action="data_source.owner_set",
            org_id=source.org_id,
            actor_user_id=user_id,
            target_type="data_source",
            target_id=source.id,
            meta={"name": source.name, "before": before, "after": after},
            ip=ip,
        )
    await session.commit()
    await session.refresh(source)
    return source


async def may_review(
    session: AsyncSession, source: DataSource, user_id: uuid.UUID, *, can_edit: bool
) -> bool:
    """Its owner, a member of its owning group, or one of the assistant's
    editors."""
    if can_edit or source.owner_user_id == user_id:
        return True
    if source.owner_group_id is None:
        return False
    found = await session.scalar(
        select(GroupMember.id).where(
            GroupMember.group_id == source.owner_group_id, GroupMember.user_id == user_id
        )
    )
    return found is not None


async def mark_reviewed(
    session: AsyncSession,
    source: DataSource,
    *,
    user_id: uuid.UUID,
    can_edit: bool,
    ip: str | None,
    now: datetime | None = None,
) -> DataSource:
    """Its content was checked: the next review is due an interval from now."""
    if not await may_review(session, source, user_id, can_edit=can_edit):
        raise Forbidden(
            "Only the source's owner, its owning group or the assistant's editors can "
            "mark it reviewed.",
            code="not_source_owner",
        )
    source.reviewed_at = now or datetime.now(UTC)
    source.reviewed_by = user_id
    source.review_notified_at = None
    await audit.record(
        session,
        action="data_source.reviewed",
        org_id=source.org_id,
        actor_user_id=user_id,
        target_type="data_source",
        target_id=source.id,
        meta={"name": source.name},
        ip=ip,
    )
    await session.commit()
    await session.refresh(source)
    return source


async def owner_addresses(session: AsyncSession, source: Owned) -> list[User]:
    """The owner, or the owning group's active members."""
    if source.owner_user_id is not None:
        ids = [source.owner_user_id]
    elif source.owner_group_id is not None:
        ids = list(
            await session.scalars(
                select(GroupMember.user_id).where(GroupMember.group_id == source.owner_group_id)
            )
        )
    else:
        return []
    rows = await session.scalars(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(
            User.id.in_(ids),
            Membership.org_id == source.org_id,
            Membership.deactivated_at.is_(None),
        )
    )
    return list(rows)


async def notify_due(session: AsyncSession, now: datetime | None = None) -> int:
    """Email the owners of sources whose review fell due, once a cycle. How
    many sources were told about."""
    from app.services import notify

    now = now or datetime.now(UTC)
    told = 0
    candidates = await session.scalars(
        select(DataSource).where(
            DataSource.review_every_days.is_not(None),
            (DataSource.owner_user_id.is_not(None)) | (DataSource.owner_group_id.is_not(None)),
            # A library copy is reviewed on its item (`library.notify_due`).
            DataSource.library_source_id.is_(None),
        )
    )
    for source in candidates:
        due = source.review_due
        if due is None or now < due:
            continue
        if source.review_notified_at is not None and source.review_notified_at >= due:
            continue  # told already this cycle
        people = await owner_addresses(session, source)
        if people:
            await notify.source_review_due(session, source, people, due)
            told += 1
        source.review_notified_at = now
    await session.commit()
    if told:
        log.info("source_reviews_due", told=told)
    return told


__all__ = [
    "Names",
    "Owned",
    "check_owner",
    "mark_reviewed",
    "may_review",
    "names_for",
    "notify_due",
    "owner_addresses",
    "set_stewardship",
]
