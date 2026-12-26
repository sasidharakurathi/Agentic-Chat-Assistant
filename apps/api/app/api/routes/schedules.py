"""Scheduled assistants (`services.schedules`): a question asked on a
timetable, for yourself or (by an assistant's editors) for a group. A
schedule is named by its id; the caller may see it only if they may change
it: its creator, or for a group's, the assistant's editors."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Response, status

from app.api.deps import (
    ChatAssistantCtx,
    ChatMembership,
    ClientIP,
    CurrentUser,
    EditableAssistantCtx,
    SessionDep,
    per_user_limit,
)
from app.schemas.schedule import ScheduleIn, ScheduleOut, ScheduleUpdate
from app.services import schedules as svc

router = APIRouter(tags=["schedules"])

#: "Run now" starts paid turns: limited per caller.
HEAVY = per_user_limit("heavy", "rate_limit_heavy")


@router.get("/schedules", response_model=list[ScheduleOut])
async def my_schedules(m: ChatMembership, session: SessionDep) -> list[ScheduleOut]:
    """Your own schedules, and the group ones you may change."""
    return await svc.views(session, await svc.mine(session, m), m)


@router.post(
    "/assistants/{assistant_id}/schedules",
    response_model=ScheduleOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_schedule(
    body: ScheduleIn, ctx: ChatAssistantCtx, session: SessionDep, ip: ClientIP
) -> ScheduleOut:
    """Ask this assistant something on a timetable: for yourself, if you can
    chat with it; for each member of a group, if you are one of its editors.
    Each run asks as each recipient, in a new conversation of theirs."""
    schedule = await svc.create(
        session, ctx.assistant, ctx.membership, body, can_edit=ctx.can_edit, ip=ip
    )
    (out,) = await svc.views(session, [schedule], ctx.membership)
    return out


@router.get("/assistants/{assistant_id}/schedules", response_model=list[ScheduleOut])
async def assistant_schedules(ctx: EditableAssistantCtx, session: SessionDep) -> list[ScheduleOut]:
    """This assistant's group schedules, for its editors. People's own
    schedules stay theirs."""
    return await svc.views(session, await svc.for_assistant(session, ctx.assistant), ctx.membership)


@router.patch("/schedules/{schedule_id}", response_model=ScheduleOut)
async def update_schedule(
    schedule_id: uuid.UUID,
    body: ScheduleUpdate,
    user: CurrentUser,
    session: SessionDep,
    ip: ClientIP,
) -> ScheduleOut:
    """Rename it, change the question or the timetable, or pause and resume it."""
    schedule, membership = await svc.addressed(session, schedule_id, user.id)
    schedule = await svc.change(session, schedule, body, actor=user.id, ip=ip)
    (out,) = await svc.views(session, [schedule], membership)
    return out


@router.delete("/schedules/{schedule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(
    schedule_id: uuid.UUID, user: CurrentUser, session: SessionDep, ip: ClientIP
) -> Response:
    """The conversations it started stay, as their recipients' own."""
    schedule, _ = await svc.addressed(session, schedule_id, user.id)
    await svc.delete(session, schedule, actor=user.id, ip=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/schedules/{schedule_id}:run",
    dependencies=[HEAVY],
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ScheduleOut,
)
async def run_schedule_now(
    schedule_id: uuid.UUID, user: CurrentUser, session: SessionDep, ip: ClientIP
) -> ScheduleOut:
    """Run it once now, as it would run on its timetable, which stays as it
    is. Its recipients get their answers in Chat within a minute or two.
    Audited."""
    schedule, membership = await svc.addressed(session, schedule_id, user.id)
    await svc.run_now(session, schedule, actor=user.id, ip=ip)
    (out,) = await svc.views(session, [schedule], membership)
    return out


__all__ = ["router"]
