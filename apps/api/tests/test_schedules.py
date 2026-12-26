"""Scheduled assistants (`services.schedules`).

- **When**: daily, weekdays or weekly at a local time, in the schedule's
  own time zone; each due moment claimed once.
- **Who**: for yourself if you can chat with the assistant; for a group
  only as one of its editors, and a group of at most fifty. A person's own
  schedule is theirs alone.
- **A run** asks as each recipient, in a new conversation of theirs, after
  the checks the message route makes; tells each by email, never with the
  answer; and pauses itself after three runs that delivered nothing.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.db.session import get_sessionmaker
from app.mail import backends
from app.models.assistant import Assistant, AssistantStatus
from app.models.conversation import Conversation, Message, MessageRole
from app.models.schedule import Schedule
from app.services import schedules
from httpx import AsyncClient
from sqlalchemy import select

from test_audiences import Org, _assistant, _org  # type: ignore[import-not-found]
from test_history_feedback import _live  # type: ignore[import-not-found]

pytestmark = pytest.mark.anyio

API = "/api/v1"
UTC_ZONE = "UTC"
KOLKATA = "Asia/Kolkata"
TIMING = {"cadence": "weekdays", "at": "09:00", "timezone": KOLKATA}


@pytest.fixture
async def org(client: AsyncClient) -> Org:
    return await _org(client)


@pytest.fixture(autouse=True)
def _empty_outbox() -> Any:
    backends.outbox.clear()
    yield
    backends.outbox.clear()


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def test_the_next_run_is_the_local_time_on_the_right_days() -> None:
    # Wednesday 29 October 2026, 02:00 UTC is 07:30 in Kolkata.
    wed = _at("2026-10-29T02:00:00")
    assert schedules.next_run("daily", None, "09:00", KOLKATA, wed) == _at("2026-10-29T03:30:00")
    # Past today's time: tomorrow.
    late = _at("2026-10-29T05:00:00")
    assert schedules.next_run("daily", None, "09:00", KOLKATA, late) == _at("2026-10-30T03:30:00")
    # Friday evening: weekdays skip to Monday.
    fri = _at("2026-10-30T12:00:00")
    assert schedules.next_run("weekdays", None, "09:00", KOLKATA, fri) == _at("2026-11-02T03:30:00")
    # Weekly on Monday (0).
    assert schedules.next_run("weekly", 0, "08:15", UTC_ZONE, wed) == _at("2026-11-02T08:15:00")
    # Exactly at the time is not "after" it.
    at_nine = _at("2026-10-29T03:30:00")
    assert schedules.next_run("daily", None, "09:00", KOLKATA, at_nine) == _at(
        "2026-10-30T03:30:00"
    )


def test_summer_time_is_followed() -> None:
    # New York leaves summer time on 1 November 2026: 9:00 is 13:00 UTC before, 14:00 after.
    before = schedules.next_run("daily", None, "09:00", "America/New_York", _at("2026-10-31T00:00"))
    after = schedules.next_run("daily", None, "09:00", "America/New_York", _at("2026-11-02T00:00"))
    assert (before.hour, after.hour) == (13, 14)


async def _create(client: AsyncClient, org: Org, aid: str, who: str, **body: Any) -> Any:
    payload = {"name": "Morning tickets", "prompt": "List the open tickets.", **TIMING, **body}
    return await client.post(f"{API}/assistants/{aid}/schedules", json=payload, headers=org.h(who))


async def _schedule(sid: str) -> Schedule:
    async with get_sessionmaker()() as s:
        row = await s.get(Schedule, uuid.UUID(sid))
        assert row is not None
        return row


async def test_anyone_who_can_chat_schedules_for_themselves_and_only_editors_for_a_group(
    client: AsyncClient, org: Org
) -> None:
    aid = await _live(client, org)
    mine = await _create(client, org, aid, "emp1")
    assert mine.status_code == 201, mine.text
    body = mine.json()
    assert (body["audience"], body["assistant_name"], body["can_edit"]) == ("me", "Helpdesk", True)
    assert body["next_run_at"] is not None

    for bad in ({"cadence": "weekly"}, {"timezone": "Mars/Olympus"}, {"at": "25:00"}):
        r = await _create(client, org, aid, "emp1", **bad)
        assert r.status_code == 422, bad
    nope = await _create(client, org, aid, "emp1", audience="group", group_id=org.group_id)
    assert (nope.status_code, nope.json()["error"]["code"]) == (403, "not_assistant_editor")
    team = await _create(client, org, aid, "builder", audience="group", group_id=org.group_id)
    assert team.status_code == 201, team.text
    assert team.json()["group_name"] == "IT"

    # A person's own schedule is theirs alone; a group's, its assistant's editors' too.
    listed = (await client.get(f"{API}/schedules", headers=org.h("emp1"))).json()
    assert [s["id"] for s in listed] == [body["id"]]
    builder = (await client.get(f"{API}/schedules", headers=org.h("builder"))).json()
    assert [s["id"] for s in builder] == [team.json()["id"]]
    other = await client.patch(
        f"{API}/schedules/{body['id']}", json={"enabled": False}, headers=org.h("builder")
    )
    assert other.status_code == 404
    group_view = await client.get(f"{API}/assistants/{aid}/schedules", headers=org.h("owner"))
    assert [s["id"] for s in group_view.json()] == [team.json()["id"]]


async def test_a_group_is_capped(
    client: AsyncClient, org: Org, monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = await _live(client, org)
    monkeypatch.setattr(schedules, "MAX_RECIPIENTS", 0)
    r = await _create(client, org, aid, "builder", audience="group", group_id=org.group_id)
    assert (r.status_code, r.json()["error"]["code"]) == (400, "group_too_large")


async def test_a_run_asks_as_each_recipient_and_tells_them(client: AsyncClient, org: Org) -> None:
    aid = await _live(client, org)
    await client.post(
        f"{API}/orgs/{org.id}/groups/{org.group_id}/members",
        json={"user_id": org.people["emp2"].user_id},
        headers=org.h("owner"),
    )
    sid = (
        await _create(client, org, aid, "builder", audience="group", group_id=org.group_id)
    ).json()["id"]
    outcome = await schedules.run(uuid.UUID(sid), now=_at("2026-10-29T03:30:00"))
    assert (outcome.delivered, outcome.failed, outcome.skipped) == (2, 0, 0)
    async with get_sessionmaker()() as s:
        convs = list(
            await s.scalars(select(Conversation).where(Conversation.schedule_id == uuid.UUID(sid)))
        )
        owners = {str(c.created_by) for c in convs}
        assert owners == {org.people["emp1"].user_id, org.people["emp2"].user_id}
        assert all(c.title == "Morning tickets · 29 Oct" for c in convs)
        first = await s.scalar(
            select(Message).where(
                Message.conversation_id == convs[0].id, Message.role == MessageRole.user
            )
        )
        assert first is not None and first.content == "List the open tickets."
    row = await _schedule(sid)
    assert (row.last_status, row.failures) == ("delivered", 0)
    assert row.last_note == "Delivered to 2."
    mails = [m for m in backends.outbox if m.kind == "schedule_ready"]
    assert len(mails) == 2
    assert all("List the open tickets" not in m.text for m in mails), "never the question"
    assert all(f"/assistants/{aid}/chat?conversation=" in m.text for m in mails)
    # Each can reply in their own.
    listed = (await client.get(f"{API}/chat/conversations", headers=org.h("emp1"))).json()
    assert [c["schedule_id"] for c in listed["items"]] == [sid]


async def test_due_schedules_are_claimed_once(client: AsyncClient, org: Org) -> None:
    aid = await _live(client, org)
    sid = (await _create(client, org, aid, "emp1")).json()["id"]
    row = await _schedule(sid)
    due_at = row.next_run_at
    assert due_at is not None
    later = due_at.replace(tzinfo=UTC) + timedelta(minutes=1)
    async with get_sessionmaker()() as s:
        assert await schedules.claim_due(s, later) == [uuid.UUID(sid)]
    async with get_sessionmaker()() as s:
        assert await schedules.claim_due(s, later) == [], "moved on: claimed once"
    moved = (await _schedule(sid)).next_run_at
    assert moved is not None and moved.replace(tzinfo=UTC) > later


async def test_a_schedule_that_delivers_nothing_pauses_itself(
    client: AsyncClient, org: Org
) -> None:
    aid = await _live(client, org)
    sid = (await _create(client, org, aid, "emp1")).json()["id"]
    async with get_sessionmaker()() as s:
        assistant = await s.get(Assistant, uuid.UUID(aid))
        assert assistant is not None
        assistant.status = AssistantStatus.archived
        await s.commit()
    for _ in range(3):
        outcome = await schedules.run(uuid.UUID(sid))
        assert (outcome.delivered, outcome.skipped) == (0, 1)
    row = await _schedule(sid)
    assert (row.enabled, row.last_status, row.failures) == (False, "failed", 3)
    assert row.last_note is not None and row.last_note.startswith("Paused after 3 runs")
    assert "isn't answering in Chat" in row.last_note
    shown = (await client.get(f"{API}/schedules", headers=org.h("emp1"))).json()[0]
    assert (shown["enabled"], shown["next_run_at"]) == (False, None)
    back = await client.patch(
        f"{API}/schedules/{sid}", json={"enabled": True}, headers=org.h("emp1")
    )
    assert back.status_code == 200 and back.json()["enabled"] is True
    assert (await _schedule(sid)).failures == 0, "turned back on afresh"


async def test_run_now_and_delete_keep_the_conversations(client: AsyncClient, org: Org) -> None:
    aid = await _live(client, org)
    sid = (await _create(client, org, aid, "emp1")).json()["id"]
    r = await client.post(f"{API}/schedules/{sid}:run", headers=org.h("emp1"))
    assert r.status_code == 202, r.text
    await schedules.drain()
    gone = await client.delete(f"{API}/schedules/{sid}", headers=org.h("emp1"))
    assert gone.status_code == 204
    listed = (await client.get(f"{API}/chat/conversations", headers=org.h("emp1"))).json()
    assert len(listed["items"]) == 1 and listed["items"][0]["schedule_id"] is None


async def test_someone_outside_the_audience_is_skipped_not_asked(
    client: AsyncClient, org: Org
) -> None:
    # Only emp2 may use it; the group "IT" holds emp1, who isn't in its audience.
    aid = await _assistant(
        client, org, audience={"kind": "people", "user_ids": [org.people["emp2"].user_id]}
    )
    await client.post(
        f"{API}/orgs/{org.id}/groups/{org.group_id}/members",
        json={"user_id": org.people["emp2"].user_id},
        headers=org.h("owner"),
    )
    made = await _create(client, org, aid, "builder", audience="group", group_id=org.group_id)
    outcome = await schedules.run(uuid.UUID(made.json()["id"]))
    assert (outcome.delivered, outcome.skipped) == (1, 1)
    row = await _schedule(made.json()["id"])
    assert row.last_status == "partial"
    assert row.last_note == "Delivered to 1. 1 skipped: not in the assistant's audience."
    async with get_sessionmaker()() as s:
        owners = list(
            await s.scalars(
                select(Conversation.created_by).where(
                    Conversation.schedule_id == uuid.UUID(made.json()["id"])
                )
            )
        )
    assert [str(o) for o in owners] == [org.people["emp2"].user_id]


async def test_two_sweeps_at_once_claim_a_moment_once(client: AsyncClient, org: Org) -> None:
    aid = await _live(client, org)
    sid = (await _create(client, org, aid, "emp1")).json()["id"]
    due_at = (await _schedule(sid)).next_run_at
    assert due_at is not None
    later = due_at.replace(tzinfo=UTC) + timedelta(minutes=1)

    async def claim() -> list[uuid.UUID]:
        async with get_sessionmaker()() as s:
            return await schedules.claim_due(s, later)

    first, second = await asyncio.gather(claim(), claim())
    assert sorted([len(first), len(second)]) == [0, 1]
