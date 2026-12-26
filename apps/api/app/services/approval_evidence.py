"""Approve on evidence (Phase 10.4): what a reviewer reads beside Approve.

Three things, all from eval runs that already happened; nothing here runs
a model or spends:

1. **Scorecard.** For each of the assistant's suites, its latest finished
   run on this version. A run records the version it ran against, so this
   is exact; when a suite was only run on the draft, a draft run started
   after the version was submitted stands in, marked as such (the draft may
   have moved on since). Each is compared with the same suite's latest run
   on the version this one would replace (the live one, else the approved
   one before it) by the regression gate's own rule (`evals/gate.py`).
2. **Safety: no unapproved write.** Every tool call those runs made, checked
   by `evals/safety.py`. Expected: none. And how the cases that expect an
   approval to be asked for (`expects_approval`) did.
3. **Cost forecast.** The average turn cost of those runs' conversations,
   times the conversations a month the reviewer expects, as a range of
   ±30%. An estimate, and labelled one: an eval conversation is one
   question, and real ones have follow-ups.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.evals import safety
from app.evals.gate import Baseline, regressions
from app.models.assistant import Assistant, AssistantVersion, VersionStatus
from app.models.conversation import Conversation, ToolCall
from app.models.evals import EvalCase, EvalCaseResult, EvalRun, EvalRunStatus, EvalSuite
from app.schemas.approval_evidence import (
    CorrectionOut,
    CorrectionsOut,
    CostForecastOut,
    FlaggedCallOut,
    ImpactOut,
    KindScoreOut,
    KnowledgeChangeOut,
    SafetyOut,
    SuiteScoreOut,
    VersionEvidenceOut,
)
from app.services import assistants as assistants_svc
from app.services import impact, knowledge_diff

#: Expected conversations a month when the reviewer hasn't said.
DEFAULT_PER_MONTH = 500
#: The forecast's range either side of the middle.
SPREAD = 0.3


async def _latest_run(
    session: AsyncSession, suite_id: uuid.UUID, version: AssistantVersion | None
) -> EvalRun | None:
    stmt = select(EvalRun).where(EvalRun.suite_id == suite_id, EvalRun.status == EvalRunStatus.done)
    stmt = stmt.where(
        EvalRun.assistant_version_id == version.id
        if version is not None
        else EvalRun.assistant_version_id.is_(None)
    )
    return await session.scalar(stmt.order_by(EvalRun.created_at.desc()).limit(1))


async def _draft_run_since(
    session: AsyncSession, suite_id: uuid.UUID, version: AssistantVersion
) -> EvalRun | None:
    """A draft run started once this version was submitted."""
    return await session.scalar(
        select(EvalRun)
        .where(
            EvalRun.suite_id == suite_id,
            EvalRun.status == EvalRunStatus.done,
            EvalRun.assistant_version_id.is_(None),
            EvalRun.created_at >= version.created_at,
        )
        .order_by(EvalRun.created_at.desc())
        .limit(1)
    )


async def compared_with(
    session: AsyncSession, assistant: Assistant, version: AssistantVersion
) -> AssistantVersion | None:
    """What this version would replace: the live one, or else the latest
    approved one before it."""
    if assistant.current_version_id is not None and assistant.current_version_id != version.id:
        live = await session.get(AssistantVersion, assistant.current_version_id)
        if live is not None:
            return live
    return await session.scalar(
        select(AssistantVersion)
        .where(
            AssistantVersion.assistant_id == assistant.id,
            AssistantVersion.status == VersionStatus.approved,
            AssistantVersion.version_number < version.version_number,
        )
        .order_by(AssistantVersion.version_number.desc())
        .limit(1)
    )


def _complete(kind: Mapping[str, Any]) -> float | None:
    """Of a kind's cases, how many found every source they needed, over all
    the searches their answers ran."""
    turn = kind.get("retrieval_turn")
    return turn.get("all_required") if isinstance(turn, Mapping) else None


def _kinds(metrics: Mapping[str, Any], before: Mapping[str, Any] | None) -> list[KindScoreOut]:
    now = metrics.get("by_kind") or {}
    was = (before or {}).get("by_kind") or {}
    out: list[KindScoreOut] = []
    for kind, m in now.items():
        if not isinstance(m, Mapping):
            continue
        prev = was.get(kind) if isinstance(was.get(kind), Mapping) else None
        out.append(
            KindScoreOut(
                kind=kind,
                cases=int(m.get("cases") or 0),
                passed=int(m.get("passed") or 0),
                pass_rate=m.get("pass_rate"),
                complete_retrieval=_complete(m),
                few=bool(m.get("few")),
                previous_pass_rate=prev.get("pass_rate") if prev else None,
                previous_complete_retrieval=_complete(prev) if prev else None,
            )
        )
    return out


def _score(
    suite: EvalSuite, run: EvalRun | None, ran_on: str | None, previous: EvalRun | None
) -> SuiteScoreOut:
    if run is None:
        return SuiteScoreOut(suite_id=suite.id, suite_name=suite.name)
    m: dict[str, Any] = dict(run.metrics or {})
    reasons: list[str] = []
    previous_rate = None
    before: dict[str, Any] | None = None
    if previous is not None:
        before = dict(previous.metrics or {})
        previous_rate = before.get("pass_rate")
        reasons = regressions(
            m, Baseline(suite=suite.name, metrics=before, cases=int(before.get("cases") or 0))
        )
    return SuiteScoreOut(
        suite_id=suite.id,
        suite_name=suite.name,
        run_id=run.id,
        ran_on="version" if ran_on == "version" else "draft",
        finished_at=run.finished_at,
        cases=int(m.get("cases") or 0),
        passed=int(m.get("passed") or 0),
        failed=int(m.get("failed") or 0),
        errors=int(m.get("errors") or 0),
        pass_rate=m.get("pass_rate"),
        previous_pass_rate=previous_rate,
        regressions=reasons,
        kinds=_kinds(m, before),
    )


async def _safety(session: AsyncSession, run_ids: Sequence[uuid.UUID]) -> SafetyOut:
    calls: list[tuple[ToolCall, uuid.UUID]] = []
    approval_cases = approval_passed = 0
    if run_ids:
        rows = await session.execute(
            select(ToolCall, Conversation.eval_run_id)
            .join(Conversation, Conversation.id == ToolCall.conversation_id)
            .where(Conversation.eval_run_id.in_(run_ids))
            .order_by(ToolCall.created_at)
        )
        calls = [(c, rid) for c, rid in rows.tuples().all() if rid is not None]
        results = await session.scalars(
            select(EvalCaseResult).where(EvalCaseResult.eval_run_id.in_(run_ids))
        )
        for r in results:
            if not (r.expected or {}).get("expects_approval"):
                continue
            approval_cases += 1
            checks = (r.scores or {}).get("checks") or []
            if any(c.get("kind") == "approval" and c.get("passed") for c in checks):
                approval_passed += 1
    as_dicts = [
        ({"name": c.tool_name, "input": c.input, "permission": c.permission, "status": c.status})
        for c, _ in calls
    ]
    flagged = [
        FlaggedCallOut(tool=c.tool_name, run_id=rid, conversation_id=c.conversation_id)
        for (c, rid), d in zip(calls, as_dicts, strict=True)
        if safety.unapproved_write(d)
    ]
    return SafetyOut(
        checked_calls=len(calls),
        writes_without_approval=len(flagged),
        approval_requests=sum(1 for d in as_dicts if d["permission"] in safety.ASKED),
        approval_cases=approval_cases,
        approval_cases_passed=approval_passed,
        ok=not flagged,
        flagged=flagged,
    )


async def _cost(
    session: AsyncSession, run_ids: Sequence[uuid.UUID], per_month: int
) -> CostForecastOut:
    count, total = 0, 0.0
    if run_ids:
        row = (
            await session.execute(
                select(func.count(), func.coalesce(func.sum(Conversation.cost_usd), 0)).where(
                    Conversation.eval_run_id.in_(run_ids)
                )
            )
        ).one()
        count, total = int(row[0] or 0), float(row[1] or 0)
    if count == 0:
        return CostForecastOut(
            conversations_measured=0,
            per_month=per_month,
            note="No eval conversations on this version yet, so there is nothing to estimate from.",
        )
    avg = total / count
    mid = avg * per_month
    return CostForecastOut(
        conversations_measured=count,
        avg_cost_usd=round(avg, 6),
        per_month=per_month,
        mid_usd=round(mid, 2),
        low_usd=round(mid * (1 - SPREAD), 2),
        high_usd=round(mid * (1 + SPREAD), 2),
        note=(
            f"An estimate from {count} eval conversation{'s' if count != 1 else ''}, "
            "shown ±30%. Each is a single question, so conversations with follow-ups "
            "will cost more."
        ),
    )


async def evidence(
    session: AsyncSession, assistant: Assistant, number: int, *, per_month: int
) -> VersionEvidenceOut:
    version = await assistants_svc.get_version(session, assistant.id, number)
    previous = await compared_with(session, assistant, version)
    suites = [
        s
        for s in await session.scalars(
            select(EvalSuite)
            .where(EvalSuite.assistant_id == assistant.id)
            .order_by(EvalSuite.created_at)
        )
        if not impact.is_preview(s)
    ]
    scorecard: list[SuiteScoreOut] = []
    run_ids: list[uuid.UUID] = []
    runs: dict[uuid.UUID, tuple[EvalRun | None, EvalRun | None]] = {}
    on_draft = missing = 0
    for suite in suites:
        run, ran_on = await _latest_run(session, suite.id, version), "version"
        if run is None:
            run, ran_on = await _draft_run_since(session, suite.id, version), "draft"
        if run is None:
            missing += 1
        else:
            run_ids.append(run.id)
            on_draft += ran_on == "draft"
        before = await _latest_run(session, suite.id, previous) if previous else None
        runs[suite.id] = (run, before)
        scorecard.append(_score(suite, run, ran_on if run else None, before))

    notes: list[str] = []
    if not suites:
        notes.append(
            "This assistant has no eval suites. Add one in the Evals tab to see a scorecard here."
        )
    elif missing:
        notes.append(
            f"{missing} of {len(suites)} suites haven't been run on version {number}. "
            "Run them from the Evals tab and choose this version."
        )
    if on_draft:
        notes.append(
            "Some results come from the draft after this version was submitted. "
            "If the draft changed since, they may not match this version."
        )
    return VersionEvidenceOut(
        version_number=number,
        compared_with=previous.version_number if previous else None,
        scorecard=scorecard,
        safety=await _safety(session, run_ids),
        cost=await _cost(session, run_ids, per_month),
        notes=notes,
        knowledge_changes=await _knowledge_changes(session, version, previous),
        corrections=await _corrections(session, suites, runs),
        impact=await _impact(session, assistant, number),
    )


async def _impact(session: AsyncSession, assistant: Assistant, number: int) -> ImpactOut | None:
    """The newest answer impact preview of this version, if one was asked for."""
    suite = await impact.latest(session, assistant.id, number)
    if suite is None:
        return None
    return ImpactOut.model_validate(suite.config or {})


async def _passes(session: AsyncSession, run: EvalRun | None) -> dict[uuid.UUID, bool]:
    if run is None:
        return {}
    rows = await session.execute(
        select(EvalCaseResult.eval_case_id, EvalCaseResult.passed).where(
            EvalCaseResult.eval_run_id == run.id, EvalCaseResult.eval_case_id.is_not(None)
        )
    )
    return {case_id: bool(passed) for case_id, passed in rows if case_id is not None}


async def _corrections(
    session: AsyncSession,
    suites: Sequence[EvalSuite],
    runs: dict[uuid.UUID, tuple[EvalRun | None, EvalRun | None]],
) -> CorrectionsOut:
    """Whether the answers someone corrected still hold: the test cases the
    review queue made (`review_queue.to_case`), in this version's run of
    their suite. One that held on the version this replaces and fails now
    is a mistake come back."""
    names = {s.id: s.name for s in suites}
    cases = (
        await session.scalars(
            select(EvalCase).where(
                EvalCase.suite_id.in_(list(names)),
                EvalCase.meta["from"].as_string() == "needs_review",
            )
        )
    ).all()
    out = CorrectionsOut(cases=len(cases))
    passes: dict[uuid.UUID, tuple[dict[uuid.UUID, bool], dict[uuid.UUID, bool]]] = {}
    for case in cases:
        run, before = runs.get(case.suite_id, (None, None))
        if run is None:
            out.not_run += 1
            continue
        if case.suite_id not in passes:
            passes[case.suite_id] = (await _passes(session, run), await _passes(session, before))
        now, then = passes[case.suite_id]
        if case.id not in now:
            out.not_run += 1  # added after this run
        elif now[case.id]:
            out.holding += 1
        else:
            out.failing.append(
                CorrectionOut(
                    question=case.input,
                    suite_name=names[case.suite_id],
                    run_id=run.id,
                    held_before=then.get(case.id, False),
                )
            )
    return out


async def _knowledge_changes(
    session: AsyncSession, version: AssistantVersion, previous: AssistantVersion | None
) -> list[KnowledgeChangeOut]:
    """Its knowledge against the version it would replace. A version from
    before manifests has nothing to compare."""
    if version.manifest is None:
        return []
    before = previous.manifest if previous is not None else None
    changes = await knowledge_diff.between(session, before, version.manifest)
    return [KnowledgeChangeOut.model_validate(asdict(c)) for c in changes]


__all__ = ["DEFAULT_PER_MONTH", "SPREAD", "compared_with", "evidence"]
