"""Indexing on a rate-limited embedding provider (a Voyage account without a
payment method allows 3 requests a minute).

On 2026-10-28, 16 sources uploaded together left 8 in "error": the worker
ran them all at once, each called Voyage at once, and each gave up after a
minute of 429s. Now calls to one host take turns (`http_retry._gate`), and a
source that still runs into the limit goes back on the queue instead of
failing (`ingest._retry_later`).
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from app.db.session import get_sessionmaker
from app.models.rag import DataSource, DataSourceStatus
from app.rag import http_retry, ingest
from httpx import AsyncClient

pytestmark = pytest.mark.anyio

API = "/api/v1"


async def test_calls_to_one_host_take_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_retry.settings, "provider_max_in_flight", 2)
    now = {"in": 0, "most": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        now["in"] += 1
        now["most"] = max(now["most"], now["in"])
        await asyncio.sleep(0.01)
        now["in"] -= 1
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await asyncio.gather(
            *(
                http_retry.post_with_retry(client, "https://api.voyageai.com/v1/x")
                for _ in range(6)
            ),
            # Another host isn't held up by this one's queue.
            http_retry.post_with_retry(client, "https://other.example/v1/x"),
        )
    assert now["most"] == 3, "two to the provider at a time, plus the other host's"


class _RateLimited:
    name, dim = "voyage-3-large", 4

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        request = httpx.Request("POST", "https://api.voyageai.com/v1/embeddings")
        response = httpx.Response(429, request=request)
        raise httpx.HTTPStatusError("429 Too Many Requests", request=request, response=response)

    async def embed_query(self, text: str) -> list[float]:  # pragma: no cover - unused
        raise AssertionError


async def _text_source(client: AsyncClient, h: dict[str, str], monkeypatch: Any) -> uuid.UUID:
    async def not_now(_source_id: uuid.UUID) -> bool:
        return True  # the API's own enqueue: the test runs the job itself

    monkeypatch.setattr("app.services.data_sources.enqueue_ingest", not_now)
    a = (await client.post(f"{API}/assistants", json={"name": "Desk"}, headers=h)).json()
    r = await client.post(
        f"{API}/assistants/{a['id']}/data-sources",
        json={"type": "text", "name": "Refund policy", "text": "Refunds take 30 days."},
        headers=h,
    )
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


async def test_a_source_that_hits_the_rate_limit_is_queued_again_not_failed(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = await _text_source(client, org_headers, monkeypatch)
    monkeypatch.setattr(ingest, "get_embedder", _RateLimited)
    requeued: list[tuple[uuid.UUID, float]] = []

    async def enqueue(source_id: uuid.UUID, *, defer_s: float = 0) -> bool:
        requeued.append((source_id, defer_s))
        return True

    monkeypatch.setattr("app.queue.enqueue_ingest", enqueue)

    async def run() -> DataSource:
        async with get_sessionmaker()() as s:
            await ingest.ingest_data_source(s, sid)
            source = await s.get(DataSource, sid)
            assert source is not None
            return source

    for attempt in range(1, ingest.RATE_LIMIT_RETRIES + 1):
        source = await run()
        assert (source.status, source.error) == (DataSourceStatus.pending, None), attempt
        assert source.ingest_report["rate_limited"]["attempts"] == attempt
        assert requeued[-1] == (sid, ingest.RATE_LIMIT_RETRY_S)

    # Out of tries: it fails like any other error, and says why.
    with pytest.raises(httpx.HTTPStatusError):
        await run()
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, sid)
        assert source is not None and source.status is DataSourceStatus.error
        assert "429" in (source.error or "")
    assert len(requeued) == ingest.RATE_LIMIT_RETRIES


async def test_a_source_is_failed_when_it_cant_be_queued_again(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Left "pending" with no job behind it, it would wait for ever."""
    sid = await _text_source(client, org_headers, monkeypatch)
    monkeypatch.setattr(ingest, "get_embedder", _RateLimited)

    async def queue_down(_source_id: uuid.UUID, *, defer_s: float = 0) -> bool:
        return False

    monkeypatch.setattr("app.queue.enqueue_ingest", queue_down)
    async with get_sessionmaker()() as s:
        with pytest.raises(httpx.HTTPStatusError):
            await ingest.ingest_data_source(s, sid)
        source = await s.get(DataSource, sid)
        assert source is not None and source.status is DataSourceStatus.error
