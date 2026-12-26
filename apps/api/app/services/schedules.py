"""Scheduled assistants: a question asked on a timetable (`models.schedule`).

"Every weekday at 9:00, list the IT tickets open for more than three days."

- **Run as each person, for each person.** A schedule is for its creator,
  or (made by one of the assistant's editors) for each member of a group.
  Each recipient's run is an ordinary live turn in a new conversation of
  theirs, so their knowledge access, their spending limit, the approval
  rules and everything else a turn checks apply unchanged, and they can
  reply to it. The checks the message route makes before a turn are made
  here too, for each recipient: the assistant answers in Chat, they are in
  its audience, and they accepted the privacy notice. One who isn't is
  skipped, and the run's note says how many were.
- **What it costs**: one turn per recipient per run, counted like any turn.
  A group is capped at `MAX_RECIPIENTS`.
- **When**: the worker's sweep, every five minutes, claims what is due by
  moving `next_run_at` on first, then runs each schedule as a job of its
  own. "Run now" runs one at once.
- **Told**: each recipient is emailed that an update is ready, with a link;
  like every notification, never what it says.
- A schedule that delivers nothing `MAX_FAILURES` runs in a row pauses
  itself, and says why.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import BadRequest, Conflict, Forbidden, NotFound
from app.config import settings
from app.db.session import get_sessionmaker
from app.logging import get_logger
from app.models.assistant import Assistant
from app.models.conversation import Message, MessageRole
from app.models.group import Group, GroupMember
from app.models.membership import Membership
from app.models.schedule import (
    MAX_FAILURES,
    NOTE_MAX,
    Schedule,
    ScheduleAudience,
    ScheduleCadence,
)
from app.models.user import User
from app.schemas.schedule import ScheduleIn, ScheduleOut, ScheduleUpdate
from app.security.access import can_edit_assistant
from app.services import audit

log = get_logger(__name__)

#: Most people one run asks for: each is a turn, paid for.
MAX_RECIPIENTS = 50
#: Schedules one person may have, and one assistant.
MAX_PER_PERSON = 10
MAX_PER_ASSISTANT = 50
#: Due schedules one sweep claims; the next sweep takes the rest.
SWEEP_BATCH = 100
_WEEKDAYS = (0, 1, 2, 3, 4)

_running: set[asyncio.Task[None]] = set()


# ── timing ───────────────────────────────────────────────────


def next_run(
    cadence: ScheduleCadence | str,
    weekday: int | None,
    at: str,
    zone: str,
    after: datetime,
) -> datetime:
    """The first moment after `after` the schedule runs, in UTC: `at` local
    time in `zone`, on the days `cadence` says."""
    tz = ZoneInfo(zone)
    hour, minute = (int(x) for x in at.split(":"))
    local = after.astimezone(tz)
    day: date = local.date()
    for _ in range(9):
        if (
            cadence == ScheduleCadence.daily
            or (cadence == ScheduleCadence.weekdays and day.weekday() in _WEEKDAYS)
            or (cadence == ScheduleCadence.weekly and day.weekday() == weekday)
        ):
            moment = datetime.combine(day, time(hour, minute), tzinfo=tz).astimezone(UTC)
            if moment > after:
                return moment
        day += timedelta(days=1)
    raise ValueError("no run time in the next week")  # pragma: no cover - the loop always finds one


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


# ── who ──────────────────────────────────────────────────────


async def _membership(
    session: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID | None
) -> Membership | None:
    if user_id is None:
        return None
    return await session.scalar(
        select(Membership).where(
            Membership.org_id == org_id,
            Membership.user_id == user_id,
            Membership.deactivated_at.is_(None),
        )
    )


async def recipients(session: AsyncSession, schedule: Schedule) -> list[Membership]:
    """Who a run asks for: its creator, or the group's active members."""
    if schedule.audience is ScheduleAudience.me:
        one = await _membership(session, schedule.org_id, schedule.created_by)
        return [one] if one is not None else []
    if schedule.group_id is None:
        return []
    rows = await session.scalars(
        select(Membership)
        .join(GroupMember, GroupMember.user_id == Membership.user_id)
        .where(
            GroupMember.group_id == schedule.group_id,
            Membership.org_id == schedule.org_id,
            Membership.deactivated_at.is_(None),
        )
        .order_by(Membership.user_id)
        .limit(MAX_RECIPIENTS)
    )
    return list(rows)


async def may_manage(session: AsyncSession, schedule: Schedule, membership: Membership) -> bool:
    """Its creator; for a group's, also the assistant's editors."""
    if schedule.created_by == membership.user_id:
        return True
    if schedule.audience is not ScheduleAudience.group:
        return False
    assistant = await session.get(Assistant, schedule.assistant_id)
    return assistant is not None and await can_edit_assistant(session, assistant, membership)


# ── making and changing ──────────────────────────────────────


async def _check_group(session: AsyncSession, org_id: uuid.UUID, group_id: uuid.UUID) -> None:
    group = await session.get(Group, group_id)
    if group is None or group.org_id != org_id:
        raise BadRequest("That group isn't in this organisation", code="group_not_found")
    size = await session.scalar(
        select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group_id)
    )
    if (size or 0) > MAX_RECIPIENTS:
        raise BadRequest(
            f"A schedule can be for a group of up to {MAX_RECIPIENTS} people: each is a "
            "separate answer, paid for. Choose a smaller group.",
            code="group_too_large",
        )


async def create(
    session: AsyncSession,
    assistant: Assistant,
    membership: Membership,
    body: ScheduleIn,
    *,
    can_edit: bool,
    ip: str | None,
    now: datetime | None = None,
) -> Schedule:
    """For yourself, if you can chat with the assistant; for a group, if you
    are one of its editors."""
    if body.audience == "group":
        if not can_edit:
            raise Forbidden(
                "Only this assistant's builders and admins can schedule it for a group",
                code="not_assistant_editor",
            )
        assert body.group_id is not None  # the schema says so
        await _check_group(session, assistant.org_id, body.group_id)
    mine = await session.scalar(
        select(func.count())
        .select_from(Schedule)
        .where(Schedule.org_id == assistant.org_id, Schedule.created_by == membership.user_id)
    )
    if (mine or 0) >= MAX_PER_PERSON:
        raise Conflict(
            f"You have {MAX_PER_PERSON} schedules already. Delete one first.",
            code="too_many_schedules",
        )
    theirs = await session.scalar(
        select(func.count()).select_from(Schedule).where(Schedule.assistant_id == assistant.id)
    )
    if (theirs or 0) >= MAX_PER_ASSISTANT:
        raise Conflict(
            f"This assistant has {MAX_PER_ASSISTANT} schedules already.",
            code="too_many_schedules",
        )
    schedule = Schedule(
        org_id=assistant.org_id,
        assistant_id=assistant.id,
        created_by=membership.user_id,
        name=body.name,
        prompt=body.prompt,
        cadence=ScheduleCadence(body.cadence),
        weekday=body.weekday,
        at=body.at,
        timezone=body.timezone,
        audience=ScheduleAudience(body.audience),
        group_id=body.group_id,
        enabled=True,
        failures=0,
    )
    schedule.next_run_at = next_run(
        schedule.cadence, schedule.weekday, schedule.at, schedule.timezone, now or datetime.now(UTC)
    )
    session.add(schedule)
    await session.flush()
    await _audit(session, "schedule.create", schedule, membership.user_id, ip)
    await session.commit()
    return schedule


async def _audit(
    session: AsyncSession, action: str, schedule: Schedule, actor: uuid.UUID, ip: str | None
) -> None:
    # Never the question itself: like a message, it stays out of the log.
    await audit.record(
        session,
        action=action,
        org_id=schedule.org_id,
        actor_user_id=actor,
        target_type="schedule",
        target_id=schedule.id,
        meta={
            "assistant_id": str(schedule.assistant_id),
            "audience": schedule.audience.value,
            "cadence": schedule.cadence.value,
        },
        ip=ip,
    )


async def addressed(
    session: AsyncSession, schedule_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[Schedule, Membership]:
    """A schedule and the caller's membership of its organisation, which may
    change it. Named by its id, the organisation comes from the schedule:
    someone outside it, or who may not change it, is told it doesn't exist
    (a person's own schedule is theirs alone)."""
    schedule = await session.get(Schedule, schedule_id)
    membership = (
        await _membership(session, schedule.org_id, user_id) if schedule is not None else None
    )
    if (
        schedule is None
        or membership is None
        or not await may_manage(session, schedule, membership)
    ):
        raise NotFound("Schedule not found", code="schedule_not_found")
    from app.db.tenancy import bind_org

    bind_org(session, schedule.org_id)
    return schedule, membership


async def change(
    session: AsyncSession,
    schedule: Schedule,
    body: ScheduleUpdate,
    *,
    actor: uuid.UUID,
    ip: str | None,
    now: datetime | None = None,
) -> Schedule:
    if body.name is not None:
        schedule.name = body.name
    if body.prompt is not None:
        schedule.prompt = body.prompt
    if body.cadence is not None and body.at is not None and body.timezone is not None:
        schedule.cadence = ScheduleCadence(body.cadence)
        schedule.weekday = body.weekday if body.cadence == "weekly" else None
        schedule.at = body.at
        schedule.timezone = body.timezone
    if body.enabled is not None:
        schedule.enabled = body.enabled
        if body.enabled:
            # Turned back on: a fresh start, so a paused one isn't paused again
            # by its old failures.
            schedule.failures = 0
    if schedule.enabled:
        schedule.next_run_at = next_run(
            schedule.cadence,
            schedule.weekday,
            schedule.at,
            schedule.timezone,
            now or datetime.now(UTC),
        )
    await _audit(session, "schedule.update", schedule, actor, ip)
    await session.commit()
    await session.refresh(schedule)
    return schedule


async def delete(
    session: AsyncSession, schedule: Schedule, *, actor: uuid.UUID, ip: str | None
) -> None:
    """The conversations it started stay, as their recipients' own."""
    await _audit(session, "schedule.delete", schedule, actor, ip)
    await session.delete(schedule)
    await session.commit()


async def mine(session: AsyncSession, membership: Membership) -> list[Schedule]:
    """Your own schedules, and the group ones you may change."""
    rows = list(
        await session.scalars(
            select(Schedule)
            .where(Schedule.org_id == membership.org_id)
            .order_by(Schedule.created_at.desc())
        )
    )
    return [s for s in rows if await may_manage(session, s, membership)]


async def for_assistant(session: AsyncSession, assistant: Assistant) -> list[Schedule]:
    """An assistant's group schedules, for its editors. People's own stay
    their own."""
    return list(
        await session.scalars(
            select(Schedule)
            .where(
                Schedule.assistant_id == assistant.id,
                Schedule.audience == ScheduleAudience.group,
            )
            .order_by(Schedule.created_at.desc())
        )
    )


async def views(
    session: AsyncSession, schedules: Iterable[Schedule], membership: Membership
) -> list[ScheduleOut]:
    rows = list(schedules)
    names = (
        {
            a.id: a.name
            for a in await session.scalars(
                select(Assistant).where(Assistant.id.in_({s.assistant_id for s in rows}))
            )
        }
        if rows
        else {}
    )
    groups = (
        {
            g.id: g.name
            for g in await session.scalars(
                select(Group).where(Group.id.in_({s.group_id for s in rows if s.group_id}))
            )
        }
        if any(s.group_id for s in rows)
        else {}
    )
    people = (
        {
            u.id: u.name or u.email
            for u in await session.scalars(
                select(User).where(User.id.in_({s.created_by for s in rows if s.created_by}))
            )
        }
        if any(s.created_by for s in rows)
        else {}
    )
    return [
        ScheduleOut(
            id=s.id,
            assistant_id=s.assistant_id,
            assistant_name=names.get(s.assistant_id, ""),
            name=s.name,
            prompt=s.prompt,
            cadence=s.cadence.value,
            weekday=s.weekday,
            at=s.at,
            timezone=s.timezone,
            audience=s.audience.value,
            group_id=s.group_id,
            group_name=groups.get(s.group_id) if s.group_id else None,
            enabled=s.enabled,
            next_run_at=s.next_run_at if s.enabled else None,
            last_run_at=s.last_run_at,
            last_status=s.last_status,
            last_note=s.last_note,
            created_by_name=people.get(s.created_by) if s.created_by else None,
            can_edit=await may_manage(session, s, membership),
            created_at=s.created_at,
        )
        for s in rows
    ]


# ── running ──────────────────────────────────────────────────


async def claim_due(session: AsyncSession, now: datetime) -> list[uuid.UUID]:
    """The enabled schedules that are due, each moved on to its next run
    first: a schedule another sweep claimed meanwhile is left to it."""
    due = list(
        await session.scalars(
            select(Schedule)
            .where(Schedule.enabled.is_(True), Schedule.next_run_at <= now)
            .order_by(Schedule.next_run_at)
            .limit(SWEEP_BATCH)
        )
    )
    claimed: list[uuid.UUID] = []
    for s in due:
        was = s.next_run_at
        moved = await session.execute(
            update(Schedule)
            .where(Schedule.id == s.id, Schedule.next_run_at == was)
            .values(next_run_at=next_run(s.cadence, s.weekday, s.at, s.timezone, now))
        )
        if moved.rowcount == 1:  # type: ignore[attr-defined]
            claimed.append(s.id)
    await session.commit()
    return claimed


async def _why_not(
    session: AsyncSession, assistant: Assistant, membership: Membership
) -> str | None:
    """What the message route would refuse this person for, or None."""
    from app.services import chat, listing, privacy

    if chat.unavailable(assistant) is not None:
        return "unavailable"
    if not await listing.can_see(session, assistant, membership):
        return "audience"
    if not await privacy.has_accepted(session, membership):
        return "notice"
    return None


def _title(schedule: Schedule, now: datetime) -> str:
    local = now.astimezone(ZoneInfo(schedule.timezone))
    return f"{schedule.name} · {local.day} {local:%b}"


async def _answered(session: AsyncSession, conversation_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(Message.id)
        .where(Message.conversation_id == conversation_id, Message.role == MessageRole.assistant)
        .limit(1)
    )
    return found is not None


@dataclass
class Outcome:
    delivered: int = 0
    failed: int = 0
    skipped: int = 0
    note: str = ""


async def _ask_for(
    session: AsyncSession,
    schedule: Schedule,
    assistant: Assistant,
    membership: Membership,
    now: datetime,
) -> bool:
    """One recipient's turn, in a new conversation of theirs. True when it
    answered."""
    from app.services import chat, notify, turns

    conv = await chat.create_conversation(
        session, assistant=assistant, user_id=membership.user_id, title=_title(schedule, now)
    )
    conv.schedule_id = schedule.id
    await session.commit()
    turn_id = await turns.start(conv.id, schedule.prompt)
    await turns.wait(turn_id)
    if not await _answered(session, conv.id):
        return False
    user = await session.get(User, membership.user_id)
    if user is not None:
        await notify.schedule_ready(session, user, assistant, schedule, conv.id)
    return True


def _note(outcome: Outcome, why: dict[str, int]) -> str:
    parts: list[str] = []
    if outcome.delivered:
        parts.append(f"Delivered to {outcome.delivered}.")
    if outcome.failed:
        parts.append(f"{outcome.failed} got no answer (a budget may be reached).")
    words = {
        "unavailable": "the assistant isn't answering in Chat",
        "audience": "not in the assistant's audience",
        "notice": "haven't accepted the privacy notice",
    }
    for reason, n in why.items():
        parts.append(f"{n} skipped: {words[reason]}.")
    return " ".join(parts)[:NOTE_MAX]


async def run(schedule_id: uuid.UUID, *, now: datetime | None = None) -> Outcome:
    """Ask the schedule's question for each recipient, and record how it went."""
    now = now or datetime.now(UTC)
    out = Outcome()
    async with get_sessionmaker()() as session:
        schedule = await session.get(Schedule, schedule_id)
        if schedule is None:
            return out
        assistant = await session.get(Assistant, schedule.assistant_id)
        people = await recipients(session, schedule) if assistant is not None else []
        why: dict[str, int] = {}
        for membership in people:
            assert assistant is not None
            reason = await _why_not(session, assistant, membership)
            if reason is not None:
                why[reason] = why.get(reason, 0) + 1
                out.skipped += 1
                continue
            try:
                answered = await _ask_for(session, schedule, assistant, membership, now)
            except Exception:
                log.exception("schedule_run_failed", schedule_id=str(schedule_id))
                await session.rollback()
                answered = False
            if answered:
                out.delivered += 1
            else:
                out.failed += 1
        await session.refresh(schedule)
        schedule.last_run_at = now
        if not people:
            schedule.last_status = "nobody"
            out.note = (
                "Nobody to ask: the group was deleted or is empty."
                if schedule.audience is ScheduleAudience.group
                else "Nobody to ask: its creator is no longer a member."
            )
        else:
            schedule.last_status = (
                "delivered"
                if out.delivered and not (out.failed or out.skipped)
                else "partial"
                if out.delivered
                else "failed"
            )
            out.note = _note(out, why)
        schedule.failures = 0 if out.delivered else schedule.failures + 1
        if schedule.failures >= MAX_FAILURES:
            schedule.enabled = False
            out.note = (
                f"Paused after {MAX_FAILURES} runs in a row delivered nothing. " + out.note
            )[:NOTE_MAX]
        schedule.last_note = out.note
        await session.commit()
    return out


async def sweep(*, now: datetime | None = None) -> int:
    """Claim what is due, and start each schedule's run."""
    now = now or datetime.now(UTC)
    async with get_sessionmaker()() as session:
        due = await claim_due(session, now)
    for schedule_id in due:
        await dispatch(schedule_id)
    return len(due)


async def run_now(
    session: AsyncSession, schedule: Schedule, *, actor: uuid.UUID, ip: str | None
) -> None:
    """Run it once now (its timetable stays as it is), audited: it starts a
    paid turn for each recipient."""
    await _audit(session, "schedule.run", schedule, actor, ip)
    await session.commit()
    await dispatch(schedule.id)


async def dispatch(schedule_id: uuid.UUID) -> None:
    """Run it on the worker when there is a queue, in this process otherwise
    (development)."""
    if settings.executor_mode == "queue":
        from app.queue import get_queue

        queue = await get_queue()
        await queue.enqueue_job(
            "run_schedule_job",
            str(schedule_id),
            _job_id=f"schedule:{schedule_id}:{uuid.uuid4().hex}",
        )
        return
    task = asyncio.create_task(_run_logged(schedule_id))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def _run_logged(schedule_id: uuid.UUID) -> None:
    try:
        await run(schedule_id)
    except Exception:
        log.exception("schedule_run_failed", schedule_id=str(schedule_id))


async def drain() -> None:
    """Wait for runs started in this process (tests, shutdown)."""
    while _running:
        await asyncio.gather(*list(_running), return_exceptions=True)


__all__ = [
    "MAX_RECIPIENTS",
    "Outcome",
    "addressed",
    "change",
    "claim_due",
    "create",
    "delete",
    "dispatch",
    "drain",
    "for_assistant",
    "mine",
    "next_run",
    "recipients",
    "run",
    "run_now",
    "sweep",
    "views",
]
