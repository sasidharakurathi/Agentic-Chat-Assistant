"""Spot checks of live answers (`services.spot_checks`).

- **Which answers**: a sampled share of the live ones that finished, from
  an approved version; never a preview, an eval's or a failed turn; each
  once, however often the sweep runs. Nothing on the fake model.
- **What it costs**: the judge's spend is the organisation's, on the
  assistant, under no conversation; the monthly cap stops the sweep.
- **Who sees what**: builders get the trend, scores only; admins also get
  the cap and the failing answers' conversations; a review-queue item the
  person sent says it failed, with the judge's reasons.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.assist.structured import AssistFailed, Spend
from app.db.session import get_sessionmaker
from app.evals import judge as judge_mod
from app.models.answer_check import AnswerCheck
from app.models.conversation import Conversation, ConversationMode, Message, Run, RunStatus
from app.models.usage import UsageEvent
from app.services import spot_checks
from httpx import AsyncClient
from sqlalchemy import select

from test_audiences import Org, _org  # type: ignore[import-not-found]
from test_history_feedback import _chat, _live, _rate  # type: ignore[import-not-found]
from test_knowledge_groups import _source, queued  # type: ignore[import-not-found]  # noqa: F401

pytestmark = pytest.mark.anyio

API = "/api/v1"
#: Late enough that every answer in a test has settled.
LATER = timedelta(minutes=5)


@pytest.fixture
async def org(client: AsyncClient) -> Org:
    return await _org(client)


def _verdict(grounded: int) -> judge_mod.Verdict:
    def score(n: int, why: str) -> judge_mod.Score:
        return judge_mod.Score(score=n, rationale=why)

    return judge_mod.Verdict(
        groundedness=score(grounded, "The refund window it gives is not in the passage."),
        correctness=score(4, "It answers the question."),
        citation_validity=None,
        refusal_appropriateness=score(5, "Answering was right."),
    )


@pytest.fixture
def judged(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The real model allowed, and the judge answering from a script: the
    answers it is asked about, in order. Groundedness 2 unless told."""
    calls: list[dict[str, Any]] = []
    plan: dict[str, Any] = {"grounded": 2, "cost": 0.01, "fail": None}

    async def judge(config: Any, **kw: Any) -> tuple[judge_mod.Verdict, Spend]:
        calls.append(kw)
        spend = Spend(model="claude-opus-5-5", tokens_in=900, tokens_out=200, cost_usd=plan["cost"])
        if plan["fail"]:
            raise AssistFailed(plan["fail"], spend)
        return _verdict(plan["grounded"]), spend

    monkeypatch.setattr("app.agent.claude_api.real_model_allowed", lambda: True)
    monkeypatch.setattr(judge_mod, "judge", judge)
    calls.append(plan)  # the first item: the plan, for a test to change
    return calls


async def _turn_on(client: AsyncClient, org: Org, percent: float = 100, cap: float = 5) -> None:
    r = await client.patch(
        f"{API}/orgs/{org.id}/settings",
        json={"spot_check_percent": percent, "spot_check_monthly_usd": cap},
        headers=org.h("owner"),
    )
    assert r.status_code == 200, r.text


async def _checks() -> list[AnswerCheck]:
    async with get_sessionmaker()() as s:
        return list(await s.scalars(select(AnswerCheck).order_by(AnswerCheck.created_at)))


def test_the_sample_is_the_share_asked_for_and_always_the_same() -> None:
    ids = [uuid.uuid4() for _ in range(20_000)]
    picked = [i for i in ids if spot_checks.sampled(i, 10)]
    assert 1_700 < len(picked) < 2_300
    assert picked == [i for i in ids if spot_checks.sampled(i, 10)]
    assert not any(spot_checks.sampled(i, 0) for i in ids)
    assert all(spot_checks.sampled(i, 100) for i in ids)


def test_a_live_answer_is_judged_without_a_reference() -> None:
    prompt = judge_mod.build_prompt("How long do refunds take?", "Five days.", None, [])
    assert judge_mod.LIVE in prompt
    assert "REFERENCE" not in prompt and "should answer this request" not in prompt


async def test_only_finished_live_answers_are_checked_and_each_once(
    client: AsyncClient, org: Org, judged: list[dict[str, Any]]
) -> None:
    aid = await _live(client, org)
    await _turn_on(client, org)
    _, live = await _chat(client, org, "emp1", aid, "How long do refunds take?")
    await _chat(client, org, "builder", aid, "draft test", mode="preview")
    # A preview of the approved version, and a turn that failed.
    pinned, _ = await _chat(client, org, "builder", aid, "version test")
    _, broken = await _chat(client, org, "emp2", aid, "Book a room")
    async with get_sessionmaker()() as s:
        conv = await s.get(Conversation, uuid.UUID(pinned))
        assert conv is not None
        conv.mode = ConversationMode.preview
        (run,) = await s.scalars(select(Run).where(Run.message_id == uuid.UUID(broken)))
        run.status = RunStatus.error
        await s.commit()
    now = datetime.now(UTC) + LATER

    assert await spot_checks.sweep(now=now) == 1
    (row,) = await _checks()
    assert str(row.message_id) == live
    assert (row.passed, row.scores["groundedness"], row.version_number) == (False, 2, 1)
    assert judged[1]["question"] == "How long do refunds take?"
    assert judged[1]["expected"] is None
    async with get_sessionmaker()() as s:
        (spent,) = await s.scalars(select(UsageEvent).where(UsageEvent.model == "claude-opus-5-5"))
    assert (spent.conversation_id, spent.user_id) == (None, None), "the organisation's"
    assert str(spent.assistant_id) == aid and float(spent.cost_usd) == pytest.approx(0.01)

    assert await spot_checks.sweep(now=now) == 0, "checked once"
    assert len(judged) == 2
    too_new = await spot_checks.sweep(now=datetime.now(UTC) - LATER)
    assert too_new == 0


async def test_nothing_is_checked_when_off_or_on_the_fake_model(
    client: AsyncClient, org: Org, judged: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = await _live(client, org)
    await _chat(client, org, "emp1", aid, "Where is the office?")
    now = datetime.now(UTC) + LATER
    assert await spot_checks.sweep(now=now) == 0, "off by default"
    await _turn_on(client, org)
    monkeypatch.setattr("app.agent.claude_api.real_model_allowed", lambda: False)
    assert await spot_checks.sweep(now=now) == 0
    assert await _checks() == []


async def test_the_monthly_cap_stops_the_sweep(
    client: AsyncClient, org: Org, judged: list[dict[str, Any]]
) -> None:
    aid = await _live(client, org)
    await _turn_on(client, org, cap=0.015)
    for q in ("one?", "two?", "three?"):
        await _chat(client, org, "emp1", aid, q)
    assert await spot_checks.sweep(now=datetime.now(UTC) + LATER) == 2, "over by one at most"
    assert len(await _checks()) == 2


async def test_a_verdict_the_judge_wont_give_is_kept_ungraded_and_billed(
    client: AsyncClient, org: Org, judged: list[dict[str, Any]]
) -> None:
    aid = await _live(client, org)
    await _turn_on(client, org)
    await _chat(client, org, "emp1", aid, "hello")
    judged[0]["fail"] = "refused"
    assert await spot_checks.sweep(now=datetime.now(UTC) + LATER) == 1
    (row,) = await _checks()
    assert (row.passed, row.scores, row.error) == (
        None,
        {},
        "The judge declined to grade this answer.",
    )
    assert float(row.cost_usd) == pytest.approx(0.01)


async def test_builders_see_scores_only_and_admins_the_conversations(
    client: AsyncClient,
    org: Org,
    judged: list[dict[str, Any]],
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    aid = await _live(client, org)
    await _turn_on(client, org)
    cid, bad = await _chat(client, org, "emp1", aid, "How long do refunds take?")
    sid = await _source(client, org.h("builder"), aid, "Refunds take 30 days.")
    async with get_sessionmaker()() as s:
        answer = await s.get(Message, uuid.UUID(bad))
        assert answer is not None
        answer.blocks = [
            *answer.blocks,
            {"type": "citation", "marker": 1, "data_source_id": sid, "title": "HR handbook"},
        ]
        await s.commit()
    now = datetime.now(UTC) + LATER
    assert await spot_checks.sweep(now=now) == 1
    judged[0]["grounded"] = 5
    await _chat(client, org, "emp2", aid, "Where is the office?")
    assert await spot_checks.sweep(now=now + LATER) == 1

    r = await client.get(f"{API}/assistants/{aid}/spot-checks", headers=org.h("builder"))
    assert r.status_code == 200, r.text
    trend = r.json()
    assert (trend["percent"], trend["pass_score"]) == (100, 3)
    week = trend["weeks"][-1]
    assert (week["checked"], week["passed"]) == (2, 1)
    assert week["averages"]["groundedness"] == 3.5
    assert trend["versions"] == [{"version_number": 1, "checked": 2, "passed": 1}]
    assert trend["failing_sources"] == [
        {"data_source_id": sid, "name": "HR handbook", "answers": 1}
    ]
    assert trend["monthly_usd"] is None and trend["spent_usd"] is None
    assert "refund" not in r.text.lower(), "no question, answer or rationale"

    admin = (await client.get(f"{API}/assistants/{aid}/spot-checks", headers=org.h("owner"))).json()
    assert admin["monthly_usd"] == 5 and admin["spent_usd"] == pytest.approx(0.02)
    failing = await client.get(
        f"{API}/assistants/{aid}/spot-checks/failing", headers=org.h("owner")
    )
    assert [(f["conversation_id"], f["scores"]["groundedness"]) for f in failing.json()] == [
        (cid, 2)
    ]
    assert "refund" not in failing.text.lower()
    nope = await client.get(f"{API}/assistants/{aid}/spot-checks/failing", headers=org.h("builder"))
    assert nope.status_code == 403
    for who in ("emp1", "builder2"):
        r = await client.get(f"{API}/assistants/{aid}/spot-checks", headers=org.h(who))
        assert r.status_code == 403, who


async def test_a_reported_answer_that_failed_says_so_with_the_reasons(
    client: AsyncClient, org: Org, judged: list[dict[str, Any]]
) -> None:
    aid = await _live(client, org)
    await _turn_on(client, org)
    cid, mid = await _chat(client, org, "emp1", aid, "How long do refunds take?")
    await spot_checks.sweep(now=datetime.now(UTC) + LATER)
    await _rate(client, org, "emp1", cid, mid, rating="down")
    r = await client.get(f"{API}/assistants/{aid}/review-queue", headers=org.h("builder"))
    (item,) = r.json()
    assert item["reasons"] == ["low_score", "thumbs_down"]
    assert [d["dimension"] for d in item["spot_check"]] == [
        "groundedness",
        "correctness",
        "refusal_appropriateness",
    ]
    assert item["spot_check"][0] == {
        "dimension": "groundedness",
        "score": 2,
        "rationale": "The refund window it gives is not in the passage.",
    }
