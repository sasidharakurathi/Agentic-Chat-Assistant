"""The assistant carries on when a request ends.

A request that waits ends the turn that asked for it (Phase 9.1). When it
ends with something to act on (done, failed, declined), a turn of its own
starts in the conversation: it is told the outcome, answers under it, and
nothing is stored as if the person had written. One withdrawn or expired
waits for the person's next message, as before.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from app.agent.events import DoneEvent
from app.config import settings
from app.db.session import get_sessionmaker
from app.models.approval import Approval
from app.models.conversation import Message, MessageRole
from app.services import chat as chat_svc
from app.services import executor, follow_up, turns
from app.services.chat import FOLLOW_UP_PROMPT
from httpx import AsyncClient
from sqlalchemy import select
from tests.pending import decide
from tests.test_chat_approvals import fake_sql
from tests.test_requests import Org, _ask, _live, _org, _run_turn

__all__ = ["fake_sql"]  # a fixture, imported for use by name

pytestmark = pytest.mark.anyio

API = "/api/v1"


@pytest.fixture(autouse=True)
def _carry_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "request_follow_up", True)


@pytest.fixture
async def org(client: AsyncClient) -> Org:
    return await _org(client)


async def _settled() -> None:
    """The request run, and any follow-up it started run to its end."""
    await executor.drain()
    await follow_up.drain()


async def _thread(cid: str) -> list[Message]:
    async with get_sessionmaker()() as s:
        rows = await s.scalars(
            select(Message)
            .where(Message.conversation_id == uuid.UUID(cid))
            .order_by(Message.created_at, Message.id)
        )
        return list(rows.all())


async def test_a_request_done_is_carried_on_from(
    client: AsyncClient, org: Org, fake_sql: dict[str, Any]
) -> None:
    aid = await _live(client, org)
    cid, rid = await _ask(client, org, aid)
    assert (await decide(client, org.h("admin"), rid, "approved")).status_code == 200
    await _settled()

    thread = await _thread(cid)
    assert [m.role for m in thread] == [
        MessageRole.user,
        MessageRole.assistant,
        MessageRole.system,
        MessageRole.assistant,
    ], "nothing stored as if Pat had written again"
    outcome, answer = thread[2], thread[3]
    assert answer.parent_id == outcome.id, "the answer follows the outcome"
    # The fake driver says back what it was asked: the outcome, then the
    # instruction to carry on.
    ref = "R-" + uuid.UUID(rid).hex[:6].upper()
    assert f"{ref} (A database change) was done." in answer.content
    assert FOLLOW_UP_PROMPT.split(":")[0] in answer.content
    async with get_sessionmaker()() as s:
        row = await s.get(Approval, uuid.UUID(rid))
        assert row is not None and row.reported_at is not None, "told once"


async def test_a_declined_request_is_carried_on_from_too(
    client: AsyncClient, org: Org, fake_sql: dict[str, Any]
) -> None:
    aid = await _live(client, org)
    cid, rid = await _ask(client, org, aid)
    assert (await decide(client, org.h("admin"), rid, "denied")).status_code == 200
    await _settled()
    roles = [m.role for m in await _thread(cid)]
    assert roles[-2:] == [MessageRole.system, MessageRole.assistant]
    assert fake_sql["ran"] == []


async def test_a_withdrawn_request_waits_for_the_person(
    client: AsyncClient, org: Org, fake_sql: dict[str, Any]
) -> None:
    aid = await _live(client, org)
    cid, rid = await _ask(client, org, aid)
    r = await client.post(f"{API}/approvals/{rid}:withdraw", headers=org.h("pat"))
    assert r.status_code == 200, r.text
    await _settled()
    roles = [m.role for m in await _thread(cid)]
    assert roles[-1] is MessageRole.system, "no turn started"


async def test_it_waits_for_the_last_request_still_open(
    client: AsyncClient, org: Org, fake_sql: dict[str, Any]
) -> None:
    """The assistant said it would carry on once its requests are decided:
    with one still waiting, nothing starts; the last one ending starts it,
    even when that one was withdrawn."""
    aid = await _live(client, org)
    cid, first = await _ask(client, org, aid)
    events: list[Any] = []
    await _run_turn(cid, "sql: UPDATE laptops SET owner = 'sam' WHERE id = 8", events)
    (prompt,) = [e for e in events if e.type == "approval_required"]
    second = prompt.approval_id

    assert (await decide(client, org.h("admin"), first, "approved")).status_code == 200
    await _settled()
    roles = [m.role for m in await _thread(cid)]
    assert roles[-1] is MessageRole.system, "the second still waits: no turn yet"

    r = await client.post(f"{API}/approvals/{second}:withdraw", headers=org.h("pat"))
    assert r.status_code == 200, r.text
    await _settled()
    thread = await _thread(cid)
    assert [m.role for m in thread][-3:] == [
        MessageRole.system,
        MessageRole.system,
        MessageRole.assistant,
    ]
    assert "was done." in thread[-1].content and "was withdrawn" in thread[-1].content


async def test_none_starts_when_it_is_switched_off(
    client: AsyncClient, org: Org, fake_sql: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "request_follow_up", False)
    aid = await _live(client, org)
    cid, rid = await _ask(client, org, aid)
    await decide(client, org.h("admin"), rid, "denied")
    await _settled()
    assert (await _thread(cid))[-1].role is MessageRole.system


async def test_one_that_ended_during_a_turn_is_carried_on_from_after_it(
    client: AsyncClient, org: Org, fake_sql: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only one turn runs per conversation, and a turn is told what ended
    before it began. One that ends while it runs is carried on from when
    it ends, so none is left untold."""
    aid = await _live(client, org)
    cid, rid = await _ask(client, org, aid)
    real = chat_svc.run_message
    calls: list[bool] = []

    async def ended_meanwhile(session: Any, **kw: Any) -> AsyncIterator[Any]:
        """The person's turn: the request is declined while it runs, after
        it was told what had ended."""
        calls.append(kw.get("follow_up", False))
        if len(calls) > 1:
            async for ev in real(session, **kw):
                yield ev
            return
        monkeypatch.setattr(settings, "request_follow_up", False)
        await decide(client, org.h("admin"), rid, "denied")
        monkeypatch.setattr(settings, "request_follow_up", True)
        yield DoneEvent(message_id="", run_id="")

    monkeypatch.setattr(chat_svc, "run_message", ended_meanwhile)
    await turns.wait(await turns.start(uuid.UUID(cid), "And the other laptop?"))
    await _settled()
    assert calls == [False, True], "a follow-up after the turn"
    roles = [m.role for m in await _thread(cid)]
    assert roles[-2:] == [MessageRole.system, MessageRole.assistant]
