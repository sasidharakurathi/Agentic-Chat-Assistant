"""The assistant carries on when a request ends.

A request that waits ends the turn that asked for it (Phase 9.1), and its
outcome used to wait for the person's next message: they confirmed, it
ran, and the task stopped there until they wrote "continue". Now a
request that ends with something to act on (done, failed or declined)
starts a turn of its own in its conversation. That turn reads the outcome
and finishes what the person asked; an open thread watches it like any
other turn.

A turn that saves a request stops there (`agent.approvals.HELD`) and says
it will carry on once it is decided; with several, it waits for the last.

Only one turn runs per conversation. A request that ends while one is
running is picked up when it ends (`turns`), so none is left untold.
"""

from __future__ import annotations

import asyncio
import uuid

from app.config import settings
from app.db.session import get_sessionmaker
from app.logging import get_logger
from app.models.approval import ApprovalStatus
from app.models.conversation import Conversation, ConversationStatus
from app.services import approvals as approvals_svc

log = get_logger(__name__)

#: The endings the assistant carries on from. One that expired or was
#: withdrawn waits for the person's next message, as before: nobody may be
#: there, or they changed their mind.
CARRY_ON = frozenset({ApprovalStatus.succeeded, ApprovalStatus.failed, ApprovalStatus.denied})

_running: set[asyncio.Task[None]] = set()


async def due(conversation_id: uuid.UUID) -> bool:
    """Whether a request in this conversation ended, untold, in a way the
    assistant carries on from, and none is still waiting: the assistant said
    it would carry on once they are decided, so it waits for the last one.
    Never for an eval run's conversation."""
    if not settings.request_follow_up:
        return False
    async with get_sessionmaker()() as session:
        conv = await session.get(Conversation, conversation_id)
        if conv is None or conv.eval_run_id is not None:
            return False
        if conv.status is not ConversationStatus.active:
            return False
        if await approvals_svc.still_open(session, conversation_id):
            return False
        rows = await approvals_svc.unreported(session, conversation_id)
    return any(r.status in CARRY_ON for r in rows)


async def dispatch(conversation_id: uuid.UUID) -> None:
    """Hand a follow-up over: to the worker when requests run on a queue
    (production; the worker runs turns for evals already, the mail worker
    can't), in this process otherwise. Never raises."""
    if not settings.request_follow_up:
        return
    if settings.executor_mode == "queue":
        from app.queue import get_queue

        try:
            queue = await get_queue()
            await queue.enqueue_job(
                "follow_up_job",
                str(conversation_id),
                _job_id=f"follow-up:{conversation_id}:{uuid.uuid4().hex}",
            )
        except Exception as exc:
            # The outcome is still told with the person's next message.
            log.warning(
                "follow_up_enqueue_failed",
                conversation_id=str(conversation_id),
                error=str(exc)[:200],
            )
        return
    task = asyncio.create_task(run(conversation_id))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def run(conversation_id: uuid.UUID) -> None:
    """Start the follow-up turn, if one is still due, and wait for it."""
    from app.services import turns

    try:
        if not await due(conversation_id):
            return
        try:
            turn_id = await turns.start(conversation_id, "", follow_up=True)
        except turns.TurnInProgress:
            # That turn picks it up when it ends.
            return
        await turns.wait(turn_id)
    except Exception:
        log.exception("follow_up_failed", conversation_id=str(conversation_id))


async def drain() -> None:
    """Wait for follow-ups started in this process (tests, shutdown)."""
    while _running:
        await asyncio.gather(*list(_running), return_exceptions=True)
