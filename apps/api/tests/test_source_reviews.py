"""Who owns a knowledge source, and keeping it checked
(`services.source_reviews`).

Out-of-date knowledge is the commonest complaint about internal assistants.
A source can have an owner (a member or a group) and a review interval; past
its due date the Sources list says so, citations say when it was last
checked, and the owner is emailed once a cycle.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.db.session import get_sessionmaker
from app.models.audit_log import AuditLog
from app.models.mail import MailMessage
from app.models.rag import DataSource
from app.services import source_reviews
from httpx import AsyncClient
from sqlalchemy import func, select
from tests.versions import go_live

from test_knowledge_groups import (  # type: ignore[import-not-found]
    _group,
    _h,
    _join,
    _live_assistant,
    _org,
    _restrict,
    queued,  # noqa: F401 - fixture
)

pytestmark = pytest.mark.anyio

API = "/api/v1"


def _steward(owner: dict[str, Any] | None = None, days: int | None = None) -> dict[str, Any]:
    return {
        "owner_user_id": (owner or {}).get("user"),
        "owner_group_id": (owner or {}).get("group"),
        "review_every_days": days,
    }


async def _set(client: AsyncClient, h: dict[str, str], aid: str, sid: str, body: Any) -> Any:
    return await client.put(
        f"{API}/assistants/{aid}/data-sources/{sid}/stewardship", json=body, headers=h
    )


async def _row(client: AsyncClient, h: dict[str, str], aid: str, sid: str) -> dict[str, Any]:
    items = (await client.get(f"{API}/assistants/{aid}/data-sources", headers=h)).json()["items"]
    return next(i for i in items if i["id"] == sid)


async def _age(sid: str, **when: datetime) -> None:
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, uuid.UUID(sid))
        assert source is not None
        for field, value in when.items():
            setattr(source, field, value)
        await s.commit()


async def test_a_source_gets_an_owner_and_a_review_interval(
    client: AsyncClient,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    org_id, people = await _org(client)
    h = _h(org_id, people["owner"])
    aid, sid = await _live_assistant(client, h)
    hr = await _group(client, org_id, h, "HR")

    r = await _set(client, h, aid, sid, _steward({"group": hr}, 91))
    assert r.status_code == 200, r.text
    row = await _row(client, h, aid, sid)
    assert row["owner"] == {"kind": "group", "id": hr, "name": "HR"}
    assert row["review_every_days"] == 91 and row["review_due"] is not None
    assert row["review_overdue"] is False
    async with get_sessionmaker()() as s:
        logged = await s.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "data_source.owner_set", AuditLog.target_id == sid)
        )
    assert logged == 1

    # A member or a group, never both; and only this organisation's.
    both = await _set(
        client, h, aid, sid, _steward({"group": hr, "user": people["pat"].user_id}, 30)
    )
    assert both.status_code == 422
    stranger = await _set(client, h, aid, sid, _steward({"group": str(uuid.uuid4())}, 30))
    assert stranger.status_code == 400
    # Only the assistant's editors set it.
    pat = await _set(client, _h(org_id, people["pat"]), aid, sid, _steward(None, 30))
    assert pat.status_code == 403


async def test_a_review_falls_due_and_is_marked_by_the_owner(
    client: AsyncClient,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    org_id, people = await _org(client)
    h = _h(org_id, people["owner"])
    aid, sid = await _live_assistant(client, h)
    await go_live(client, aid, h)
    hr = await _group(client, org_id, h, "HR")
    await _join(client, org_id, h, hr, people["pat"])
    assert (await _set(client, h, aid, sid, _steward({"group": hr}, 30))).status_code == 200
    await _age(sid, indexed_at=datetime.now(UTC) - timedelta(days=40))
    row = await _row(client, h, aid, sid)
    assert row["review_overdue"] is True, "30 days after its last index"

    def reviewed(who: str) -> Any:
        return client.post(
            f"{API}/assistants/{aid}/data-sources/{sid}:reviewed",
            headers=_h(org_id, people[who]),
        )

    # sam is in neither the owning group nor among the editors.
    assert (await reviewed("sam")).status_code == 403
    # pat can't edit the assistant, but is in the owning group.
    done = await reviewed("pat")
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["review_overdue"] is False and body["reviewed_by_name"]
    assert body["review_due"] > datetime.now(UTC).isoformat()


async def test_the_owner_is_emailed_once_a_cycle(
    client: AsyncClient,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    org_id, people = await _org(client)
    h = _h(org_id, people["owner"])
    aid, sid = await _live_assistant(client, h)
    owner = {"user": people["pat"].user_id}
    assert (await _set(client, h, aid, sid, _steward(owner, 30))).status_code == 200

    async def emails() -> int:
        async with get_sessionmaker()() as s:
            told = await s.scalar(
                select(func.count())
                .select_from(MailMessage)
                .where(MailMessage.kind == "source_review_due")
            )
        return int(told or 0)

    async def sweep(now: datetime) -> int:
        async with get_sessionmaker()() as s:
            return await source_reviews.notify_due(s, now)

    now = datetime.now(UTC)
    assert await sweep(now) == 0, "not due yet"
    await _age(sid, indexed_at=now - timedelta(days=31))
    assert await sweep(now) == 1
    assert await sweep(now + timedelta(days=1)) == 0, "told already this cycle"
    assert await emails() == 1
    # Reviewed, then due again a cycle later: told again.
    await _age(sid, reviewed_at=now - timedelta(days=31), review_notified_at=None)
    assert await sweep(now) == 1
    assert await emails() == 2


async def test_citations_show_the_owner_only_of_sources_the_reader_may_read(
    client: AsyncClient,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    org_id, people = await _org(client)
    h = _h(org_id, people["owner"])
    aid, sid = await _live_assistant(client, h)
    hr = await _group(client, org_id, h, "HR")
    await _join(client, org_id, h, hr, people["pat"])
    assert (await _set(client, h, aid, sid, _steward({"group": hr}, 30))).status_code == 200
    assert (await _restrict(client, h, aid, sid, [hr])).status_code == 200
    await go_live(client, aid, h)

    def asked_by(who: str) -> Any:
        return client.get(
            f"{API}/assistants/{aid}/source-stewards",
            params={"ids": [sid]},
            headers=_h(org_id, people[who]),
        )

    pat = await asked_by("pat")
    assert pat.status_code == 200, pat.text
    (seen,) = pat.json()
    assert seen["owner"]["name"] == "HR" and seen["review_overdue"] is False
    # sam can't read its only source, so it isn't his assistant at all.
    assert (await asked_by("sam")).status_code == 404
