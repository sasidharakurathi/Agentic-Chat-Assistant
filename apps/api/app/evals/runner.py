"""Run a suite: every case through the real chat path, then score it
(task 6.1, plan §11.2).

Each case is one message in its own hidden conversation, answered by
`chat.run_message` exactly as a user's would be, except that it is pinned
to the version under test and nobody is there to approve anything
(`chat.Unattended`). So a result has what any turn has: a run row, its
steps, its trace, and its spend on the ledger and against the budgets.
That spend is builder testing's (Phase 9.7): every ledger row a case
writes is under its hidden conversation, judge and retrieval included, so
it counts toward the builder budget and never the pilot's.

A case with follow-ups (Phase 9.8) asks its question, then each follow-up
in order, all in that one conversation, as a person would. The rule for
grading it: the checks, the judge and retrieval are about the LAST answer
(and the last question), except `tools` and `expects_approval`, which look
at every call any of the case's turns made, because the tool a case wants
is often the one its first question needed. Cost adds up across the turns
(it is the conversation's). A turn that fails stops the case there: it is
failed, with the reason and which turn it was. A case without follow-ups
is scored exactly as before, and its result has no `turns`.

Then three kinds of score, each optional:

- the free checks the case asked for (`evals/checks.py`);
- retrieval metrics, when the case has labels (`evals/labels.py`): for one
  search of the question, and for every search the case's turns ran (KG-0),
  both over what the version under test may search;
- the judge's rubric, when the suite wants it and the real model is on
  (`evals/judge.py`).

Cases run one after another. A run is a background job, not something
anyone waits on, and one at a time keeps an eval from taking every turn
slot from people who are chatting.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import anthropic
import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import claude_api
from app.agent.events import DoneEvent, ErrorEvent, ToolCallEvent
from app.assist.structured import AssistFailed, Spend
from app.db.session import get_sessionmaker
from app.evals import judge as judge_mod
from app.evals.aggregate import summarize, verdict
from app.evals.checks import run_checks
from app.evals.labels import score_retrieval, score_turn_retrieval, searches_of
from app.logging import get_logger
from app.models.assistant import Assistant, AssistantVersion
from app.models.conversation import Conversation, Message, ToolCall
from app.models.evals import EvalCase, EvalCaseResult, EvalRun, EvalRunStatus, EvalSuite
from app.models.rag import Chunk
from app.models.usage import UsageEvent, UsageKind
from app.rag import usage as rag_usage
from app.schemas.assistant_config import AssistantConfig
from app.schemas.evals import QUESTION_KIND_KEY, EvalExpected, EvalLabels, EvalSuiteConfig
from app.services import budgets, chat, manifest

log = get_logger(__name__)

#: Error codes after which no later case could run either.
_STOPS_THE_RUN = frozenset({"budget_exceeded", "builder_budget"})
TITLE_CHARS = 80
#: How much of each earlier answer the judge is shown, for context (9.8).
CONTEXT_CHARS = 1_500


@dataclass
class _Turn:
    """What one case's turn produced. For a case with follow-ups (Phase
    9.8), the case as a whole: the last answer and its sources, every turn's
    tools and calls, the first error, and the conversation's cost."""

    answer: str = ""
    tools: list[str] = field(default_factory=list)
    #: Every call the turn made, with how it was permitted (Phase 10.4):
    #: `{"name", "input", "permission", "status"}`, from its ToolCall rows.
    calls: list[dict[str, Any]] = field(default_factory=list)
    passages: list[judge_mod.Passage] = field(default_factory=list)
    #: (chunk id, source id) of each passage the answers cited (KG-0).
    cited: list[tuple[str, str | None]] = field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
    message_id: str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    cost_usd: float = 0.0
    duration_ms: int = 0
    #: Each turn of a case with follow-ups, for the results view (9.8).
    turns: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class UnderTest:
    """The config under test (for the judge's model and retrieval settings),
    and what its searches may cover, as its own kb_search sees it."""

    config: AssistantConfig
    #: Its sources, when it searches only some.
    source_ids: list[uuid.UUID] | None = None
    #: On a published version, the knowledge it was approved with (7b.1):
    #: scored against what is current, its evidence would measure another
    #: version's documents. None on the draft, which searches what is current.
    documents: frozenset[uuid.UUID] | None = None


def _sources(config: AssistantConfig) -> list[uuid.UUID] | None:
    return [uuid.UUID(s) for s in config.rag.source_ids] or None


async def _config(session: AsyncSession, run: EvalRun, assistant: Assistant) -> UnderTest:
    if run.assistant_version_id is not None:
        version = await session.get(AssistantVersion, run.assistant_version_id)
        if version is not None:
            config, frozen = await manifest.frozen_for(
                session, version, AssistantConfig.model_validate(version.config)
            )
            return UnderTest(config, _sources(config), frozen.documents)
    config = AssistantConfig.model_validate(assistant.draft_config)
    return UnderTest(config, _sources(config))


def _spend_row(run: EvalRun, spend: Spend, conv_id: uuid.UUID) -> UsageEvent:
    return UsageEvent(
        org_id=run.org_id,
        assistant_id=run.assistant_id,
        # Under the case's conversation: builder testing's (Phase 9.7).
        conversation_id=conv_id,
        kind=UsageKind.llm,
        model=spend.model,
        tokens_in=spend.tokens_in,
        tokens_out=spend.tokens_out,
        cost_usd=spend.cost_usd,
    )


async def _recover(session: AsyncSession, run: EvalRun, case: EvalCase) -> None:
    """After a failure mid-case: drop the broken transaction and reload the
    rows the rest of the case still reads (a rollback expires them)."""
    await session.rollback()
    await session.refresh(run)
    await session.refresh(case)


async def _open_conversation(session: AsyncSession, run: EvalRun, case: EvalCase) -> uuid.UUID:
    """The case's hidden conversation: every one of its turns goes here."""
    title = " ".join(case.input.split())[:TITLE_CHARS]
    conv = Conversation(
        assistant_id=run.assistant_id,
        assistant_version_id=run.assistant_version_id,
        org_id=run.org_id,
        created_by=run.created_by,
        # Named up front, so the turn doesn't pay to title it.
        title=f"Eval: {title}",
        eval_run_id=run.id,
    )
    session.add(conv)
    await session.commit()
    return conv.id


async def _conversation_cost(session: AsyncSession, conv_id: uuid.UUID) -> float:
    spent = await session.scalar(select(Conversation.cost_usd).where(Conversation.id == conv_id))
    return float(spent or 0)


async def _ask(
    session: AsyncSession, run: EvalRun, case: EvalCase, conv_id: uuid.UUID, text: str
) -> _Turn:
    """Send one message in the case's conversation and read what came back."""
    turn = _Turn()
    started = time.perf_counter()
    pin = chat.Unattended(version_id=run.assistant_version_id)
    try:
        stream = chat.run_message(session, conversation_id=conv_id, text=text, unattended=pin)
        async with contextlib.aclosing(stream) as events:
            async for ev in events:
                if isinstance(ev, ToolCallEvent):
                    turn.tools.append(ev.name)
                elif isinstance(ev, ErrorEvent):
                    turn.error, turn.error_code = ev.message, ev.code
                elif isinstance(ev, DoneEvent):
                    turn.message_id, turn.run_id, turn.trace_id = (
                        ev.message_id,
                        ev.run_id,
                        ev.trace_id,
                    )
    except Exception as exc:
        # One broken case is a failed case, not a failed suite.
        log.exception("eval_turn_failed", eval_run_id=str(run.id), case_id=str(case.id))
        await _recover(session, run, case)
        turn.error = f"The turn failed before it could answer ({type(exc).__name__})."
    turn.duration_ms = int((time.perf_counter() - started) * 1000)

    if turn.message_id is not None:
        message = await session.get(Message, uuid.UUID(turn.message_id))
        if message is not None:
            turn.answer = message.content
            cited = citations(message)
            turn.cited = [
                (str(b.get("chunk_id", "")), b.get("data_source_id") or None) for b in cited
            ]
            turn.passages = await cited_passages(session, cited)
    return turn


def citations(message: Message) -> list[dict[str, Any]]:
    """The answer's citation blocks, in order."""
    return [b for b in message.blocks or [] if b.get("type") == "citation"]


async def cited_passages(
    session: AsyncSession, cited: list[dict[str, Any]]
) -> list[judge_mod.Passage]:
    """What the judge reads for each citation: the passage as the assistant saw it."""
    full = await _passage_texts(session, cited)
    return [
        judge_mod.Passage(
            marker=int(b.get("marker", 0)),
            title=str(b.get("title", "")),
            text=full.get(str(b.get("chunk_id", "")), str(b.get("snippet", ""))),
        )
        for b in cited
    ]


async def _passage_texts(session: AsyncSession, cited: list[dict[str, Any]]) -> dict[str, str]:
    """The whole text of each cited passage, by chunk id. The judge reads these, not the
    citation's snippet: a snippet is cut short for the chip, so an answer that used the rest
    of the passage looked ungrounded. A passage deleted since keeps its snippet."""
    ids: list[uuid.UUID] = []
    for b in cited:
        with contextlib.suppress(ValueError, TypeError):
            ids.append(uuid.UUID(str(b.get("chunk_id"))))
    if not ids:
        return {}
    rows = await session.execute(select(Chunk.id, Chunk.content).where(Chunk.id.in_(ids)))
    return {str(chunk_id): content for chunk_id, content in rows}


def _turn_row(text: str, turn: _Turn, cost_usd: float) -> dict[str, Any]:
    """One turn as the result's `scores["turns"]` keeps it (Phase 9.8)."""
    return {
        "input": text,
        "output": turn.answer,
        "tools": list(turn.tools),
        "error": turn.error,
        "cost_usd": round(max(cost_usd, 0.0), 6),
        "duration_ms": turn.duration_ms,
        "run_id": turn.run_id,
        "trace_id": turn.trace_id,
    }


async def _take_turn(
    session: AsyncSession, run: EvalRun, case: EvalCase
) -> tuple[_Turn, uuid.UUID]:
    """Ask the case's question, then each follow-up (Phase 9.8), in one
    conversation of its own. Returns the case as one `_Turn` (see there)."""
    conv_id = await _open_conversation(session, run, case)
    messages = [case.input, *case.follow_ups]
    multi = len(messages) > 1
    whole = _Turn()
    spent_before = 0.0
    for n, text in enumerate(messages, start=1):
        turn = await _ask(session, run, case, conv_id, text)
        spent = await _conversation_cost(session, conv_id)
        if multi:
            whole.turns.append(_turn_row(text, turn, spent - spent_before))
        spent_before = spent
        # The last turn asked is the one graded.
        whole.answer, whole.passages = turn.answer, turn.passages
        whole.tools += turn.tools
        whole.cited += turn.cited
        whole.duration_ms += turn.duration_ms
        if turn.run_id is not None:
            whole.message_id, whole.run_id, whole.trace_id = (
                turn.message_id,
                turn.run_id,
                turn.trace_id,
            )
        if turn.error is not None:
            whole.error_code = turn.error_code
            whole.error = (
                f"Turn {n} of {len(messages)} failed, so the case stopped there: {turn.error}"
                if multi
                else turn.error
            )
            break
    whole.cost_usd = spent_before
    # Every call of every turn: `tools` and `expects_approval` look at all.
    whole.calls = [
        {"name": c.tool_name, "input": c.input, "permission": c.permission, "status": c.status}
        for c in await session.scalars(
            select(ToolCall)
            .where(ToolCall.conversation_id == conv_id)
            .order_by(ToolCall.created_at)
        )
    ]
    return whole, conv_id


def _last_question(case: EvalCase, turn: _Turn) -> str:
    return str(turn.turns[-1]["input"]) if turn.turns else case.input


def _graded_question(case: EvalCase, turn: _Turn) -> str:
    """The question the last answer answers. For a case with follow-ups
    (Phase 9.8), the last message asked, with the turns before it for
    context: "and if I lost my phone?" means little on its own."""
    earlier = turn.turns[:-1]
    if not earlier:
        return _last_question(case, turn)
    lines = ["Earlier in this conversation:"]
    for row in earlier:
        lines.append(f"User: {row['input']}")
        lines.append(f"Assistant: {str(row['output'])[:CONTEXT_CHARS]}")
    lines += ["", f"The question being graded: {turn.turns[-1]['input']}"]
    return "\n".join(lines)


async def _retrieval(
    session: AsyncSession,
    run: EvalRun,
    case: EvalCase,
    labels: EvalLabels,
    tested: UnderTest,
    conv_id: uuid.UUID,
    turn: _Turn,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, float]:
    """Retrieval scores for a labelled case: for one search of the last
    question asked (9.8), and for every search the case's turns ran and
    every passage they cited (KG-0). And what the lookups cost."""
    if not labels.any:
        return None, None, 0.0
    if not tested.config.rag.enabled:
        why = {"error": "This version has no knowledge base, so retrieval wasn't scored."}
        return why, why, 0.0
    rag = tested.config.rag.retrieval
    try:
        with rag_usage.meter() as used:
            scores = await score_retrieval(
                session,
                assistant_id=run.assistant_id,
                question=_last_question(case, turn),
                labels=labels,
                config=rag,
                source_ids=tested.source_ids,
                documents=tested.documents,
            )
            whole = await score_turn_retrieval(
                session,
                assistant_id=run.assistant_id,
                labels=labels,
                config=rag,
                searches=searches_of(turn.calls),
                cited=turn.cited,
                source_ids=tested.source_ids,
                documents=tested.documents,
            )
    except Exception as exc:
        log.exception("eval_retrieval_failed", eval_run_id=str(run.id), case_id=str(case.id))
        await _recover(session, run, case)
        why = {"error": f"Retrieval couldn't be scored ({type(exc).__name__})."}
        return why, why, 0.0
    for line in used.rows():
        session.add(
            UsageEvent(
                org_id=run.org_id,
                assistant_id=run.assistant_id,
                conversation_id=conv_id,
                kind=UsageKind(line.kind),
                model=line.model,
                tokens_in=line.tokens,
                tokens_out=0,
                cost_usd=line.cost_usd,
            )
        )
    return scores, whole, used.cost_usd


async def _judge(
    session: AsyncSession,
    run: EvalRun,
    case: EvalCase,
    expected: EvalExpected,
    turn: _Turn,
    config: AssistantConfig,
    suite: EvalSuiteConfig,
    conv_id: uuid.UUID,
) -> tuple[dict[str, Any] | None, float]:
    """The judge's verdict, and what it cost. None when it doesn't apply:
    the suite doesn't want it, the real model is off, or there is no answer
    to grade."""
    if not suite.judge or turn.error or not claude_api.real_model_allowed():
        return None, 0.0
    over = (await budgets.gate(session, run.org_id, run.assistant_id, builder=True)).exceeded
    if over is not None:
        return {"error": over.exceeded_message()}, 0.0
    try:
        result, spend = await judge_mod.judge(
            config,
            question=_graded_question(case, turn),
            answer=turn.answer,
            expected=expected,
            passages=turn.passages,
        )
    except AssistFailed as exc:
        session.add(_spend_row(run, exc.spend, conv_id))  # billed all the same
        why = (
            "The judge declined to grade this answer."
            if exc.reason == "refused"
            else "The judge's verdict was cut off or malformed."
        )
        return {"error": why}, exc.spend.cost_usd
    except anthropic.APIError as exc:
        log.warning("eval_judge_failed", error=type(exc).__name__)
        return {"error": "The judge model couldn't be reached."}, 0.0
    session.add(_spend_row(run, spend, conv_id))
    return result.as_dict(suite.pass_score), spend.cost_usd


def _kind(case: EvalCase) -> str | None:
    """What kind of question the case asks (KG-0), if its author said."""
    kind = (case.meta or {}).get(QUESTION_KIND_KEY)
    return kind if isinstance(kind, str) and kind else None


async def run_case(
    session: AsyncSession,
    run: EvalRun,
    case: EvalCase,
    tested: UnderTest,
    suite: EvalSuiteConfig,
) -> tuple[EvalCaseResult, str | None]:
    """One case, scored. The second value is the turn's error code, if any."""
    config = tested.config
    expected = EvalExpected.model_validate(case.expected or {})
    labels = EvalLabels.model_validate(case.labels or {})
    turn, conv_id = await _take_turn(session, run, case)

    checks = run_checks(
        expected,
        answer=turn.answer,
        tools=turn.tools,
        citations=len(turn.passages),
        calls=turn.calls,
    )
    retrieval, retrieval_turn, retrieval_cost = await _retrieval(
        session, run, case, labels, tested, conv_id, turn
    )
    judged, judge_cost = await _judge(session, run, case, expected, turn, config, suite, conv_id)
    scores: dict[str, Any] = {
        "checks": [c.as_dict() for c in checks],
        "judge": judged,
        "retrieval": retrieval,
        "retrieval_turn": retrieval_turn,
        "tools": turn.tools,
        "citations": len(turn.passages),
    }
    if (kind := _kind(case)) is not None:
        # Kept with the result, so the run's numbers by kind can always be
        # rebuilt from its rows, whatever the case says now.
        scores["kind"] = kind
    if turn.turns:
        # Only a case with follow-ups has them (Phase 9.8).
        scores["turns"] = turn.turns
    result = EvalCaseResult(
        eval_run_id=run.id,
        eval_case_id=case.id,
        org_id=run.org_id,
        position=case.position,
        input=case.input,
        expected=expected.model_dump(),
        output=turn.answer,
        scores=scores,
        passed=verdict(scores, turn.error),
        error=turn.error,
        cost_usd=turn.cost_usd + retrieval_cost + judge_cost,
        duration_ms=turn.duration_ms,
        conversation_id=conv_id,
        run_id=uuid.UUID(turn.run_id) if turn.run_id else None,
        trace_id=turn.trace_id,
    )
    return result, turn.error_code


async def _finish(session: AsyncSession, run_id: uuid.UUID, error: str | None) -> None:
    """Write the run's metrics and final status from its result rows."""
    run = await session.get(EvalRun, run_id, populate_existing=True)
    if run is None:
        return
    rows = (
        await session.scalars(
            select(EvalCaseResult)
            .where(EvalCaseResult.eval_run_id == run_id)
            .order_by(EvalCaseResult.position)
        )
    ).all()
    run.metrics = summarize(
        {"scores": r.scores, "passed": r.passed, "error": r.error} for r in rows
    )
    run.done_cases = len(rows)
    run.cost_usd = sum(float(r.cost_usd) for r in rows)
    run.finished_at = datetime.now(UTC)
    if run.status is not EvalRunStatus.cancelled:
        run.status = EvalRunStatus.failed if error else EvalRunStatus.done
        run.error = error
    await session.commit()


async def _cancelled(session: AsyncSession, run_id: uuid.UUID) -> bool:
    status = await session.scalar(select(EvalRun.status).where(EvalRun.id == run_id))
    return status is None or status is EvalRunStatus.cancelled


async def _run_cases(session: AsyncSession, run: EvalRun) -> str | None:
    """Every case in order. Returns why the run stopped early, if it did."""
    suite = await session.get(EvalSuite, run.suite_id)
    assistant = await session.get(Assistant, run.assistant_id)
    if suite is None or assistant is None:
        return "The suite or its assistant was deleted."
    suite_config = EvalSuiteConfig.model_validate(suite.config or {})
    tested = await _config(session, run, assistant)
    case_ids = (
        await session.scalars(
            select(EvalCase.id).where(EvalCase.suite_id == suite.id).order_by(EvalCase.position)
        )
    ).all()
    run_id = run.id
    for case_id in case_ids:
        if await _cancelled(session, run_id):
            return None
        # Loaded afresh each time: a failed step in an earlier case rolls the session back,
        # which expires every row it holds, and an expired case read here can't load itself
        # (MissingGreenlet). A case deleted mid-run is skipped.
        case = await session.get(EvalCase, case_id, populate_existing=True)
        if case is None:
            continue
        result, code = await run_case(session, run, case, tested, suite_config)
        session.add(result)
        run.done_cases += 1
        run.cost_usd = float(run.cost_usd) + float(result.cost_usd)
        await session.commit()
        if code in _STOPS_THE_RUN:
            return result.error
    return None


async def run(run_id: uuid.UUID) -> None:
    """The job: take a queued run to done, failed or cancelled."""
    async with get_sessionmaker()() as session:
        run = await session.get(EvalRun, run_id)
        if run is None or run.status is not EvalRunStatus.queued:
            return  # deleted, cancelled, or already picked up
        run.status = EvalRunStatus.running
        run.started_at = datetime.now(UTC)
        await session.commit()

        error: str | None = "The run was interrupted before it finished."
        try:
            error = await _run_cases(session, run)
        except Exception as exc:
            log.exception("eval_run_failed", eval_run_id=str(run_id))
            await session.rollback()
            error = f"The run stopped unexpectedly ({type(exc).__name__})."
        finally:
            # Also reached when the job is cancelled (its timeout, a worker
            # shutdown): a run left "running" would block the suite forever.
            with anyio.CancelScope(shield=True), contextlib.suppress(asyncio.CancelledError):
                await _finish(session, run_id, error)


__all__ = ["UnderTest", "citations", "cited_passages", "run", "run_case"]
