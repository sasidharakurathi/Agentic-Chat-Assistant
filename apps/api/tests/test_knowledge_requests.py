"""Questions the knowledge couldn't answer, put to a person who can
(`services.knowledge_requests`): asked by a builder, answered by the person
or group asked, and the answer becomes a source they own."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.db.session import get_sessionmaker
from app.models.mail import MailMessage
from app.models.rag import DataSource
from httpx import AsyncClient
from sqlalchemy import func, select

from test_knowledge_groups import (  # type: ignore[import-not-found]
    _group,
    _h,
    _join,
    _org,
    queued,  # noqa: F401 - fixture
)

pytestmark = pytest.mark.anyio

API = "/api/v1"


async def _assistant(client: AsyncClient, h: dict[str, str]) -> str:
    return str(
        (await client.post(f"{API}/assistants", json={"name": "Desk"}, headers=h)).json()["id"]
    )


async def _ask(client: AsyncClient, h: dict[str, str], aid: str, **who: Any) -> Any:
    return await client.post(
        f"{API}/assistants/{aid}/knowledge-requests",
        json={"question": "Can I return a gift card?", "note": "From the review queue.", **who},
        headers=h,
    )


async def _mine(client: AsyncClient, h: dict[str, str]) -> list[dict[str, Any]]:
    r = await client.get(f"{API}/knowledge-requests", headers=h)
    assert r.status_code == 200, r.text
    return list(r.json())


async def test_the_person_asked_answers_and_it_becomes_their_source(
    client: AsyncClient,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    org_id, people = await _org(client)
    builder, pat, sam = (_h(org_id, people[n]) for n in ("owner", "pat", "sam"))
    aid = await _assistant(client, builder)

    r = await _ask(client, builder, aid, asked_user_id=people["pat"].user_id)
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert (r.json()["asked_name"], r.json()["status"]) == ("pat", "open")
    async with get_sessionmaker()() as s:
        emailed = await s.scalar(
            select(func.count())
            .select_from(MailMessage)
            .where(MailMessage.kind == "knowledge_request")
        )
    assert emailed == 1
    assert [q["question"] for q in await _mine(client, pat)] == ["Can I return a gift card?"]
    assert await _mine(client, sam) == [], "put to pat, not to sam"

    nope = await client.post(
        f"{API}/knowledge-requests/{rid}:answer", json={"text": "Yes."}, headers=sam
    )
    assert nope.status_code == 403
    done = await client.post(
        f"{API}/knowledge-requests/{rid}:answer",
        json={"text": "No: gift cards are never refundable."},
        headers=pat,
    )
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "answered" and done.json()["answered_by_name"]
    source_id = uuid.UUID(done.json()["answer_source_id"])
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, source_id)
        assert source is not None
        assert source.name == "Answer: Can I return a gift card?"
        assert "gift cards are never refundable" in (source.config or {}).get("text", "")
        assert str(source.owner_user_id) == people["pat"].user_id
        assert source.review_every_days == 182
    assert source_id in queued, "indexed now; live with the next approved version"
    again = await client.post(
        f"{API}/knowledge-requests/{rid}:answer", json={"text": "Again."}, headers=pat
    )
    assert again.status_code == 409
    assert await _mine(client, pat) == [], "answered: no longer waiting"


async def test_a_group_is_asked_and_one_of_them_declines(
    client: AsyncClient,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    org_id, people = await _org(client)
    builder, pat, sam = (_h(org_id, people[n]) for n in ("owner", "pat", "sam"))
    aid = await _assistant(client, builder)
    hr = await _group(client, org_id, builder, "HR")
    await _join(client, org_id, builder, hr, people["sam"])

    rid = (await _ask(client, builder, aid, asked_group_id=hr)).json()["id"]
    assert await _mine(client, pat) == []
    (seen,) = await _mine(client, sam)
    assert (seen["asked_kind"], seen["asked_name"]) == ("group", "HR")
    r = await client.post(
        f"{API}/knowledge-requests/{rid}:decline",
        json={"reason": "Finance owns gift cards."},
        headers=sam,
    )
    assert r.status_code == 200, r.text
    listed = (
        await client.get(f"{API}/assistants/{aid}/knowledge-requests", headers=builder)
    ).json()
    assert (listed[0]["status"], listed[0]["declined_reason"]) == (
        "declined",
        "Finance owns gift cards.",
    )


async def test_one_person_or_one_group_is_asked(
    client: AsyncClient,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    org_id, people = await _org(client)
    builder = _h(org_id, people["owner"])
    aid = await _assistant(client, builder)
    hr = await _group(client, org_id, builder, "HR")
    both = await _ask(client, builder, aid, asked_user_id=people["pat"].user_id, asked_group_id=hr)
    assert both.status_code == 422
    nobody = await _ask(client, builder, aid)
    assert nobody.status_code == 422
    stranger = await _ask(client, builder, aid, asked_user_id=str(uuid.uuid4()))
    assert stranger.status_code == 400, "only members of this organisation"
    # Only the assistant's editors ask.
    pat = await _ask(client, _h(org_id, people["pat"]), aid, asked_user_id=people["sam"].user_id)
    assert pat.status_code == 403
