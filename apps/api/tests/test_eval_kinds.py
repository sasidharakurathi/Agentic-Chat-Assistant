"""Measuring retrieval by kind of question (KG-0, docs/research/knowledge-graphs.md
§3.11 and §4.1 G1).

Before anyone builds a knowledge graph, the evals have to be able to say
whether one would help: a graph wins some multi-hop questions and loses
single-fact and no-answer ones, so one pooled number would hide exactly the
trade-off. So a case says what kind of question it asks, a run reports each
kind on its own, "found every source it needed" is a measure, retrieval is
scored over every search the answer ran (the agent searches several times),
and a version's evidence searches the knowledge it was approved with.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.db.session import get_sessionmaker
from app.evals import runner
from app.evals.aggregate import summarize
from app.evals.gate import Baseline, regressions
from app.evals.labels import score_retrieval, score_turn_retrieval, searches_of
from app.models.rag import Chunk
from app.schemas.assistant_config import RagRetrieval
from app.schemas.evals import MIN_CASES_PER_KIND, EvalCaseIn, EvalLabels
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from tests import lexical_rag
from tests.versions import go_live

from test_frozen_versions import (  # type: ignore[import-not-found]
    _assistant,
    _index,
    _source,
    _version,
)

pytestmark = pytest.mark.anyio

API = "/api/v1"
LOOSE = RagRetrieval(min_score=0.0)


# ── a case's kind ────────────────────────────────────────────


def test_a_case_names_one_of_the_known_kinds_or_none() -> None:
    named = {"question_kind": "multi_hop"}
    assert EvalCaseIn(input="q", metadata=named).metadata == named
    # "kind" is the author's own tag, as before: any value.
    assert EvalCaseIn(input="q", metadata={"kind": "follow-up"}).metadata == {"kind": "follow-up"}
    with pytest.raises(ValidationError, match="kind must be one of"):
        EvalCaseIn(input="q", metadata={"question_kind": "bridge"})


# ── a run's numbers by kind ──────────────────────────────────


def _row(kind: str | None, passed: bool, turn: dict[str, Any] | None = None) -> dict[str, Any]:
    scores: dict[str, Any] = {"checks": [], "retrieval_turn": turn}
    if kind is not None:
        scores["kind"] = kind
    return {"passed": passed, "error": None, "scores": scores}


def test_each_kind_is_reported_on_its_own_and_says_when_it_has_too_few_cases() -> None:
    found = {"recall": 1.0, "all_required": True, "hit": True}
    half = {"recall": 0.5, "all_required": False, "hit": True}
    rows = [
        _row("unanswerable", True),
        _row("multi_hop", True, found),
        _row("multi_hop", False, half),
        _row(None, True),
        *[_row("single_fact", True, found) for _ in range(MIN_CASES_PER_KIND)],
    ]
    m = summarize(rows)
    assert list(m["by_kind"]) == ["single_fact", "multi_hop", "unanswerable"], "in the kinds' order"
    hop = m["by_kind"]["multi_hop"]
    assert (hop["cases"], hop["passed"], hop["pass_rate"], hop["few"]) == (2, 1, 0.5, True)
    assert hop["retrieval_turn"] == {"cases": 2, "recall": 0.75, "all_required": 0.5, "missed": 0}
    assert m["by_kind"]["single_fact"]["few"] is False
    assert m["by_kind"]["unanswerable"]["retrieval_turn"] is None
    assert m["retrieval_turn"]["all_required"] == round(26 / 27, 4), "over the scored cases"
    assert summarize([_row(None, True)])["by_kind"] is None, "no kinds, no breakdown"


def test_a_run_from_before_complete_retrieval_reports_it_as_not_measured() -> None:
    old = {"recall": 1.0, "reciprocal_rank": 1.0, "ndcg": 1.0, "hit": True}
    m = summarize([{"passed": True, "error": None, "scores": {"retrieval": old}}])
    assert m["retrieval"]["all_required"] is None
    assert m["retrieval_turn"] is None


def _kinds(recall: float, cases: int) -> dict[str, Any]:
    kind = {"cases": cases, "pass_rate": 1.0, "few": cases < MIN_CASES_PER_KIND}
    kind["retrieval_turn"] = {"recall": recall, "all_required": recall}
    return {"cases": cases, "pass_rate": 1.0, "errors": 0, "by_kind": {"multi_hop": kind}}


def test_the_gate_compares_a_kind_only_when_both_runs_have_enough_cases_of_it() -> None:
    enough = MIN_CASES_PER_KIND
    baseline = Baseline(suite="s", metrics=_kinds(0.8, enough), cases=enough)
    assert regressions(_kinds(0.8, enough), baseline) == []
    assert regressions(_kinds(0.5, enough), baseline) == [
        "multi-hop questions: answer-level recall fell to 0.5000 from a baseline of 0.8000 "
        "(allowed drop 0.02)",
        "multi-hop questions: answer-level complete retrieval fell to 0.5000 from a baseline "
        "of 0.8000 (allowed drop 0.02)",
    ]
    few = Baseline(suite="s", metrics=_kinds(0.8, enough - 1), cases=enough - 1)
    assert regressions(_kinds(0.0, enough - 1), few) == [], "one case in a few is noise"
    assert regressions(_kinds(0.0, enough - 1), baseline) == [
        f"only {enough - 1} of the baseline's {enough} cases ran"
    ], "too few now: not compared by kind, but the shrunken suite still fails"
    gone = {"cases": enough, "pass_rate": 1.0, "errors": 0}
    assert any("was not measured" in r for r in regressions(gone, baseline))


# ── retrieval over the whole answer ──────────────────────────


def test_only_searches_that_ran_count() -> None:
    calls = [
        {"name": "mcp__caps__kb_search", "input": {"query": "refunds"}, "status": "success"},
        {"name": "mcp__caps__kb_search", "input": {"query": "denied"}, "status": "error"},
        {"name": "mcp__caps__sql_query", "input": {"sql": "select 1"}, "status": "success"},
        {"name": "kb_search", "input": {"query": "returns form", "k": 2}, "status": "success"},
    ]
    assert searches_of(calls) == [{"query": "refunds"}, {"query": "returns form", "k": 2}]


async def _two_sources(client: AsyncClient, h: dict[str, str]) -> tuple[str, str, str]:
    aid = await _assistant(client, h, rag={"enabled": True})
    policy = await _source(client, h, aid, "Refund policy")
    form = await _source(client, h, aid, "Returns form")
    await _index(policy, "Refunds after thirty days need the returns paperwork filed first.")
    await _index(form, "Logistics staff process returns paperwork within two working days.")
    return aid, policy, form


async def test_an_answer_that_searched_twice_found_both_sources_one_search_did_not(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    lexical_rag.install(monkeypatch)
    aid, policy, form = await _two_sources(client, org_headers)
    labels = EvalLabels(relevant_sources=["Refund policy", "Returns form"])
    question = "What do refunds after thirty days need?"
    async with get_sessionmaker()() as s:
        once = await score_retrieval(
            s,
            assistant_id=uuid.UUID(aid),
            question=question,
            labels=labels,
            config=LOOSE.model_copy(update={"rerank_top_n": 1}),
        )
        assert once is not None
        assert (once["recall"], once["all_required"]) == (0.5, False), "the policy only"

        async def whole(searches: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
            scored = await score_turn_retrieval(
                s,
                assistant_id=uuid.UUID(aid),
                labels=labels,
                config=LOOSE.model_copy(update={"rerank_top_n": 1}),
                searches=searches,
                **kw,
            )
            assert scored is not None
            return scored

        # The follow-up the hint asks for: who handles the paperwork it named.
        followed = await whole([{"query": question}, {"query": "logistics staff working days"}])
        assert (followed["searches"], followed["found"], followed["all_required"]) == (2, 2, True)
        alone = await whole([{"query": question}])
        assert (alone["recall"], alone["all_required"]) == (0.5, False)
        # What it cited counts too: a passage carried over from an earlier turn.
        cited = await whole([{"query": question}], cited=[("chunk-x", form)])
        assert cited["all_required"] is True
        # A search kb_search would have refused found nothing, as it did then.
        refused = await whole(
            [{"query": question, "source_ids": [form]}], source_ids=[uuid.UUID(policy)]
        )
        assert (refused["found"], refused["hit"]) == (0, False)
        # No search at all: nothing found, and said so.
        none = await whole([])
        assert (none["searches"], none["recall"], none["all_required"]) == (0, 0.0, False)


# ── a version's evidence ─────────────────────────────────────


async def _chunk_of(document_id: uuid.UUID) -> str:
    async with get_sessionmaker()() as s:
        chunk = await s.scalar(select(Chunk.id).where(Chunk.document_id == document_id))
        assert chunk is not None
        return str(chunk)


async def test_a_versions_run_is_scored_against_the_knowledge_it_was_approved_with(
    client: AsyncClient, org_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case's turn on version 1 answers from the approved copy (7b.1),
    so its retrieval must be scored there too: scored against the current
    copy, version 1's evidence would measure the draft's documents."""
    lexical_rag.install(monkeypatch)
    aid = await _assistant(
        client, org_headers, rag={"enabled": True, "retrieval": {"min_score": 0.0}}
    )
    sid = await _source(client, org_headers, aid, "Refund policy")
    approved = await _index(sid, "Refunds take 14 days to arrive.")
    await go_live(client, aid, org_headers)
    await _index(sid, "Refunds take 30 days to arrive.")
    gold = await _chunk_of(approved)

    r = await client.post(
        f"{API}/assistants/{aid}/eval-suites",
        json={"name": "Refunds", "config": {"judge": False}},
        headers=org_headers,
    )
    suite = str(r.json()["id"])
    case = {
        "input": "search: how long do refunds take",
        "labels": {"relevant_chunk_ids": [gold]},
        "metadata": {"question_kind": "single_fact", "kind": "a tag of the author's"},
    }
    r = await client.post(
        f"{API}/eval-suites/{suite}/cases:bulk", json={"cases": [case]}, headers=org_headers
    )
    assert r.status_code == 200, r.text
    monkeypatch.setattr("app.queue.enqueue_eval", _queued)

    async def scored_on(version: str | None) -> dict[str, Any]:
        r = await client.post(
            f"{API}/eval-suites/{suite}/runs",
            json={"assistant_version_id": version},
            headers=org_headers,
        )
        assert r.status_code == 202, r.text
        await runner.run(uuid.UUID(r.json()["id"]))
        run = (await client.get(f"{API}/eval-runs/{r.json()['id']}", headers=org_headers)).json()
        assert run["status"] == "done", run.get("error")
        return dict(run)

    v1 = await scored_on(str((await _version(aid, 1)).id))
    scores = v1["results"][0]["scores"]
    assert scores["kind"] == "single_fact"
    assert scores["retrieval"]["recall"] == 1.0, "one search, on the approved copy"
    assert scores["retrieval_turn"]["searches"] == 1
    assert scores["retrieval_turn"]["all_required"] is True, "the turn's own search, again"
    assert v1["metrics"]["by_kind"]["single_fact"]["few"] is True

    draft = await scored_on(None)
    scores = draft["results"][0]["scores"]
    assert scores["retrieval"]["recall"] == 0.0, "the draft searches the current copy"
    assert scores["retrieval_turn"]["all_required"] is False


async def _queued(_run_id: uuid.UUID) -> bool:
    return True
