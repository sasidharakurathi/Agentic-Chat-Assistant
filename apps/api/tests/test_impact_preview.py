"""Answer impact preview (`services.impact`): the same questions asked of the
live version and a submitted one, and which answers change. The questions
are ones builders can already see (eval cases, review-queue questions)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app import queue
from app.agent import claude_api
from app.assist.structured import Spend
from app.services import impact
from httpx import AsyncClient
from tests.versions import go_live, submit

pytestmark = pytest.mark.anyio

API = "/api/v1"


async def _assistant_with_cases(client: AsyncClient, h: dict[str, str]) -> str:
    aid = (await client.post(f"{API}/assistants", json={"name": "Desk"}, headers=h)).json()["id"]
    r = await client.post(
        f"{API}/assistants/{aid}/eval-suites",
        json={"name": "Basics", "config": {"judge": False}},
        headers=h,
    )
    sid = r.json()["id"]
    cases = [
        {"input": "How long do refunds take?"},
        {"input": "Who checks returns?"},
        {"input": "A conversation", "follow_ups": ["and then?"]},
    ]
    r = await client.post(f"{API}/eval-suites/{sid}/cases:bulk", json={"cases": cases}, headers=h)
    assert r.status_code == 200, r.text
    return str(aid)


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """The job, asked for instead of run."""
    queued: list[uuid.UUID] = []

    async def enqueue(suite_id: uuid.UUID) -> bool:
        queued.append(suite_id)
        return True

    monkeypatch.setattr(queue, "enqueue_impact", enqueue)
    return queued


async def test_a_preview_asks_both_versions_and_says_which_answers_change(
    client: AsyncClient,
    org_headers: dict[str, str],
    held: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = org_headers
    aid = await _assistant_with_cases(client, h)
    await go_live(client, aid, h)
    await submit(client, aid, h, "Version 2")

    r = await client.post(f"{API}/assistants/{aid}/versions/2/impact", headers=h)
    assert r.status_code == 202, r.text
    assert (r.json()["status"], r.json()["live_version"]) == ("queued", 1)
    (suite_id,) = held
    again = await client.post(f"{API}/assistants/{aid}/versions/2/impact", headers=h)
    assert again.status_code == 409, "one at a time"

    # The comparison: the real model's verdict, here a stand-in.
    monkeypatch.setattr(claude_api, "real_model_allowed", lambda: True)
    compared: list[str] = []

    async def ask(_config: Any, *, prompt: str, output: Any, **_kw: Any) -> Any:
        compared.append(prompt)
        verdict = output.model_validate(
            {"pairs": [{"pair": 1, "changed": True, "what_changed": "45 days, not 30."}]}
        )
        return verdict, Spend(
            model="claude-haiku-5-5", tokens_in=500, tokens_out=30, cost_usd=0.00008
        )

    monkeypatch.setattr(impact.structured, "ask", ask)
    await impact.run(suite_id)

    evidence = (await client.get(f"{API}/assistants/{aid}/versions/2/evidence", headers=h)).json()
    shown = evidence["impact"]
    assert (shown["status"], shown["asked"], shown["changed"]) == ("done", 2, 1)
    first, second = shown["items"]
    assert first["question"] == "How long do refunds take?" and first["changed"] is True
    assert first["what_changed"] == "45 days, not 30."
    assert first["before"] and first["after"], "both answers, side by side"
    assert second["changed"] is False
    assert "PAIR 2" in compared[0], "both questions in one call"
    # The hidden suite is the preview's, not the builders'.
    suites = (await client.get(f"{API}/assistants/{aid}/eval-suites", headers=h)).json()["suites"]
    assert [s["name"] for s in suites] == ["Basics"]
    assert [s["suite_name"] for s in evidence["scorecard"]] == ["Basics"]


async def test_offline_answers_are_compared_word_for_word(
    client: AsyncClient,
    org_headers: dict[str, str],
    held: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = org_headers
    aid = await _assistant_with_cases(client, h)
    await go_live(client, aid, h)
    await submit(client, aid, h, "Version 2")
    assert (await client.post(f"{API}/assistants/{aid}/versions/2/impact", headers=h)).is_success
    monkeypatch.setattr(claude_api, "real_model_allowed", lambda: False)
    await impact.run(held[0])
    shown = (await client.get(f"{API}/assistants/{aid}/versions/2/evidence", headers=h)).json()[
        "impact"
    ]
    assert shown["status"] == "done" and shown["asked"] == 2
    for item in shown["items"]:
        assert item["changed"] is (item["before"].strip() != item["after"].strip())


async def test_a_preview_needs_something_live_and_an_admin(
    client: AsyncClient, org_headers: dict[str, str], held: list[uuid.UUID]
) -> None:
    from test_orgs import _register  # type: ignore[import-not-found]

    h = org_headers
    aid = await _assistant_with_cases(client, h)
    await submit(client, aid, h, "Version 1")
    r = await client.post(f"{API}/assistants/{aid}/versions/1/impact", headers=h)
    assert r.status_code == 400 and r.json()["error"]["code"] == "impact_nothing_live"

    stranger = await _register(client, "stranger@example.com")
    r = await client.post(
        f"{API}/assistants/{aid}/versions/1/impact",
        headers={**stranger.headers, "X-Org-Id": h["X-Org-Id"]},
    )
    assert r.status_code in (403, 404), "not theirs to ask"
    assert held == []


async def test_questions_people_sent_come_first_and_each_question_once(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app.db.session import get_sessionmaker
    from app.models.assistant import Assistant

    aid = await _assistant_with_cases(client, org_headers)

    async def sent(*_a: Any, **_k: Any) -> list[Any]:
        return [
            SimpleNamespace(question="Who checks returns?"),
            SimpleNamespace(question="Can I return a gift card?"),
        ]

    monkeypatch.setattr(impact.review_queue, "listing", sent)
    async with get_sessionmaker()() as s:
        assistant = await s.get(Assistant, uuid.UUID(aid))
        assert assistant is not None
        asked = await impact._questions(s, assistant)
    assert asked == [
        ("Who checks returns?", "review"),
        ("Can I return a gift card?", "review"),
        ("How long do refunds take?", "eval"),
    ], "a case with follow-ups is a conversation, not a question"
