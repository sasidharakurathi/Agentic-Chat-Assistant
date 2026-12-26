"""Contradictions between sources (`rag.conflicts`): after a source is
indexed, its passages are compared with the closest passages of the
assistant's other sources, and what conflicts is kept on its report."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from app.agent import claude_api
from app.assist.structured import AssistFailed, Spend
from app.db.session import get_sessionmaker
from app.models.rag import DataSource, DataSourceStatus
from app.models.usage import UsageEvent
from app.rag import conflicts
from httpx import AsyncClient
from sqlalchemy import select

pytestmark = pytest.mark.anyio

API = "/api/v1"


async def _two_sources(client: AsyncClient, h: dict[str, str], monkeypatch: Any) -> tuple[str, str]:
    async def not_now(_source_id: uuid.UUID) -> bool:
        return True

    monkeypatch.setattr("app.services.data_sources.enqueue_ingest", not_now)
    a = (await client.post(f"{API}/assistants", json={"name": "Desk"}, headers=h)).json()
    ids = []
    for name in ("Refund policy", "Old FAQ"):
        r = await client.post(
            f"{API}/assistants/{a['id']}/data-sources",
            json={"type": "text", "name": name, "text": "x"},
            headers=h,
        )
        ids.append(r.json()["id"])
    return ids[0], ids[1]


def _pair(this: str, other_text: str, other_id: str) -> Any:
    chunk = SimpleNamespace(content=this, id=uuid.uuid4())
    hit = SimpleNamespace(content=other_text, id=uuid.uuid4())
    return (chunk, hit, SimpleNamespace(id=uuid.UUID(other_id), name="Old FAQ"))


async def _report(sid: str) -> dict[str, Any]:
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, uuid.UUID(sid))
        assert source is not None
        return dict((source.ingest_report or {}).get("conflicts") or {})


async def test_a_contradiction_is_kept_on_the_sources_report(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    policy, faq = await _two_sources(client, org_headers, monkeypatch)
    monkeypatch.setattr(claude_api, "real_model_allowed", lambda: True)
    pairs = [
        _pair("Refunds take 30 days.", "Refunds take 45 days.", faq),
        _pair("Our shop opens at 9.", "Delivery is free over 60 pounds.", faq),
    ]

    async def near(_session: Any, _source: Any) -> list[Any]:
        return pairs

    asked: list[str] = []

    async def ask(_config: Any, *, prompt: str, output: Any, **_kw: Any) -> Any:
        asked.append(prompt)
        found = {
            "pair": 1,
            "conflicting": True,
            "this_says": "30 days",
            "other_says": "45 days",
            "why": "Refund time.",
        }
        unrelated = {**found, "pair": 2, "conflicting": False, "why": "Not a conflict."}
        verdict = output.model_validate({"conflicts": [found, {**found, "pair": 9}, unrelated]})
        return verdict, Spend(
            model="claude-haiku-5-5", tokens_in=800, tokens_out=40, cost_usd=0.0001
        )

    monkeypatch.setattr(conflicts, "_pairs", near)
    monkeypatch.setattr(conflicts.structured, "ask", ask)
    async with get_sessionmaker()() as s:
        await conflicts.check(s, uuid.UUID(policy))

    report = await _report(policy)
    assert report["pairs"] == 2
    assert report["found"] == [
        {
            "other_source_id": faq,
            "other_name": "Old FAQ",
            "this_says": "30 days",
            "other_says": "45 days",
            "why": "Refund time.",
        }
    ], "a pair number the model made up is dropped, and one it says doesn't conflict"
    assert "PAIR 2" in asked[0] and "Refunds take 45 days." in asked[0]
    async with get_sessionmaker()() as s:
        spent = list(
            await s.scalars(select(UsageEvent).where(UsageEvent.model == "claude-haiku-5-5"))
        )
    assert len(spent) == 1 and float(spent[0].cost_usd) == pytest.approx(0.0001)

    r = await client.get(
        f"{API}/assistants/{(await _assistant_of(policy))}/data-sources", headers=org_headers
    )
    row = next(i for i in r.json()["items"] if i["id"] == policy)
    assert row["ingest_report"]["conflicts"]["found"][0]["other_name"] == "Old FAQ"


async def _assistant_of(sid: str) -> str:
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, uuid.UUID(sid))
        assert source is not None
        return str(source.assistant_id)


async def test_offline_the_check_says_it_was_skipped(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    policy, _ = await _two_sources(client, org_headers, monkeypatch)
    monkeypatch.setattr(claude_api, "real_model_allowed", lambda: False)
    async with get_sessionmaker()() as s:
        await conflicts.check(s, uuid.UUID(policy))
    report = await _report(policy)
    assert (report["skipped"], report["found"]) == ("offline", [])


async def test_an_unreadable_verdict_finds_nothing_and_still_counts_its_spend(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    policy, faq = await _two_sources(client, org_headers, monkeypatch)
    monkeypatch.setattr(claude_api, "real_model_allowed", lambda: True)

    async def near(_session: Any, _source: Any) -> list[Any]:
        return [_pair("a", "b", faq)]

    async def unreadable(*_a: Any, **_k: Any) -> Any:
        raise AssistFailed(
            "unreadable",
            Spend(model="claude-haiku-5-5", tokens_in=10, tokens_out=5, cost_usd=0.00001),
        )

    monkeypatch.setattr(conflicts, "_pairs", near)
    monkeypatch.setattr(conflicts.structured, "ask", unreadable)
    async with get_sessionmaker()() as s:
        await conflicts.check(s, uuid.UUID(policy))
        spent = await s.scalar(select(UsageEvent).where(UsageEvent.model == "claude-haiku-5-5"))
    assert (await _report(policy))["found"] == []
    assert spent is not None, "billed all the same"


async def test_the_check_is_queued_only_after_a_source_is_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import worker

    queued: list[uuid.UUID] = []

    async def enqueue(source_id: uuid.UUID) -> None:
        queued.append(source_id)

    statuses = iter([DataSourceStatus.ready, DataSourceStatus.error])

    async def ingest(_session: Any, _sid: uuid.UUID) -> None:
        return None

    class _Session:
        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *_: Any) -> None:
            return None

        async def get(self, *_: Any) -> Any:
            return SimpleNamespace(status=next(statuses))

    monkeypatch.setattr(worker, "ingest_data_source", ingest)
    monkeypatch.setattr(worker, "get_sessionmaker", lambda: _Session)
    monkeypatch.setattr(worker.queue, "enqueue_conflict_check", enqueue)
    sid = str(uuid.uuid4())
    await worker.ingest_data_source_job({}, sid)
    await worker.ingest_data_source_job({}, sid)
    assert queued == [uuid.UUID(sid)], "checked once: after the index that came out ready"
