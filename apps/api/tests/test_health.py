from __future__ import annotations

import asyncio

import pytest
from app.api.routes import health
from httpx import AsyncClient


async def test_healthz(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "version" in body


async def _ok() -> str:
    return "ok"


async def test_readyz_reports_db_ok(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # The database alone: Redis and storage are whatever this machine runs,
    # and on a busy one they missed the 2 s limit and failed the probe.
    for check in ("_redis", "_storage"):
        monkeypatch.setattr(health, check, _ok)
    resp = await client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json()["checks"]["database"] == "ok"


async def test_a_database_check_that_times_out_reports_unavailable(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 503 saying so, not a 500: the check runs on a connection of its own,
    so cancelling it can't break the request's session."""

    async def stuck() -> str:
        await asyncio.sleep(5)
        return "ok"  # pragma: no cover

    for check in ("_redis", "_storage"):
        monkeypatch.setattr(health, check, _ok)
    monkeypatch.setattr(health, "_database", stuck)
    monkeypatch.setattr(health, "CHECK_TIMEOUT_S", 0.05)
    resp = await client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["checks"]["database"] == "error: timed out"


async def test_request_id_header_present(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.headers.get("x-request-id")
