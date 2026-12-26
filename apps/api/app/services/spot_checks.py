"""Spot checks of live answers: the judge grades a sample, for a trend line.

Evals say how a version does on the questions someone wrote down; this says
how it does on the ones people really ask. A sweep (the worker's, every
fifteen minutes) picks a share of the live answers from the last two days
(`Switches.spot_check_percent`; off by default) and asks the judge the same
four questions as an eval case (`evals.judge`), with no reference answer.

- **Which answers**: live conversations only, never previews or evals; a
  turn that finished (not one that failed, declined or was stopped), from
  an approved version. The answer's id decides whether it is in the sample,
  so a sweep that runs twice picks the same ones, and each is checked once.
- **What it costs**: one call to the judge model (the version's
  `models.judge`) per answer, on the ledger as the organisation's spend on
  the assistant: the org's and the assistant's budgets count it, and one
  that is reached stops it. Spot checks have their own monthly cap
  (`spot_check_monthly_usd`) too, looked at before each answer, so they go
  over it by one check at most. Only on the real model.
- **Who sees what**: the assistant's builders see the trend (how many passed
  each week, the average of each score, which sources failing answers
  cited), never a question, an answer or a rationale: the privacy notice
  promises builders see only what people choose to send (8.7). An admin
  also gets the failing answers' conversations, to open with a recorded
  reason. A failing check of an answer in the review queue (one the person
  sent) is said on that item, with the judge's rationale.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

import anthropic
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import claude_api
from app.assist.structured import AssistFailed, Spend
from app.db.session import get_sessionmaker
from app.evals import judge as judge_mod
from app.evals import runner
from app.logging import get_logger
from app.models.answer_check import AnswerCheck
from app.models.assistant import Assistant, AssistantVersion
from app.models.budget import BudgetPeriod
from app.models.conversation import (
    Conversation,
    ConversationMode,
    Message,
    MessageRole,
    Run,
    RunStatus,
)
from app.models.organization import Organization
from app.models.rag import DataSource
from app.models.usage import UsageEvent, UsageKind
from app.schemas.assistant_config import AssistantConfig
from app.services import budgets, org_settings, review_queue
from app.services.org_settings import Switches

log = get_logger(__name__)

#: Answers this recent are looked at, so a sweep that missed a day catches up.
LOOKBACK = timedelta(days=2)
#: An answer is left this long first, so its turn has settled.
SETTLE = timedelta(minutes=2)
#: Answers checked for one organisation in one sweep.
PER_SWEEP = 20
#: Answers looked at for one organisation in one sweep, before sampling.
SCAN = 2_000
#: An answer passes when every score that applied is at least this: an eval
#: suite's default, so the two read the same.
PASS_SCORE = 3
#: Weeks the trend covers, this one included.
WEEKS = 12
#: Sources named under "what failing answers cited".
TOP_SOURCES = 5
#: The sample is drawn in steps of 0.01%.
_SCALE = 10_000


def sampled(message_id: uuid.UUID, percent: float) -> bool:
    """Whether this answer is in the sample: by its id, so always the same."""
    return percent > 0 and message_id.int % _SCALE < percent * _SCALE / 100


def _aware(at: datetime) -> datetime:
    """SQLite hands back naive datetimes; they are UTC."""
    return at if at.tzinfo else at.replace(tzinfo=UTC)


async def spent_this_month(
    session: AsyncSession, org_id: uuid.UUID, now: datetime | None = None
) -> float:
    start, _ = budgets.period_bounds(BudgetPeriod.month, now or datetime.now(UTC))
    total = await session.scalar(
        select(func.coalesce(func.sum(AnswerCheck.cost_usd), 0)).where(
            AnswerCheck.org_id == org_id, AnswerCheck.created_at >= start
        )
    )
    return float(total or 0)


@dataclass
class Candidate:
    message: Message
    run: Run
    assistant_id: uuid.UUID


async def candidates(
    session: AsyncSession, org_id: uuid.UUID, percent: float, now: datetime
) -> list[Candidate]:
    """The sampled live answers not checked yet, newest first."""
    rows = await session.execute(
        select(Message, Run, Conversation.assistant_id)
        .join(Run, Run.message_id == Message.id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .outerjoin(AnswerCheck, AnswerCheck.message_id == Message.id)
        .where(
            Message.org_id == org_id,
            Message.role == MessageRole.assistant,
            Conversation.mode == ConversationMode.live,
            Conversation.eval_run_id.is_(None),
            Run.status == RunStatus.ok,
            Run.version_number.is_not(None),
            Message.created_at >= now - LOOKBACK,
            Message.created_at <= now - SETTLE,
            AnswerCheck.id.is_(None),
        )
        .order_by(Message.created_at.desc())
        .limit(SCAN)
    )
    out: list[Candidate] = []
    seen: set[uuid.UUID] = set()
    for message, run, assistant_id in rows.tuples():
        if message.id in seen or not sampled(message.id, percent):
            continue
        seen.add(message.id)
        out.append(Candidate(message, run, assistant_id))
        if len(out) == PER_SWEEP:
            break
    return out


async def _config(
    session: AsyncSession, assistant_id: uuid.UUID, number: int | None
) -> AssistantConfig | None:
    version = await session.scalar(
        select(AssistantVersion).where(
            AssistantVersion.assistant_id == assistant_id,
            AssistantVersion.version_number == number,
        )
    )
    return AssistantConfig.model_validate(version.config) if version is not None else None


def _not_graded(exc: AssistFailed) -> str:
    if exc.reason == "refused":
        return "The judge declined to grade this answer."
    return "The judge's verdict was cut off or malformed."


async def check(session: AsyncSession, candidate: Candidate) -> AnswerCheck | None:
    """Grade one answer and keep the verdict, with its spend on the ledger.
    None when the version that answered is gone. Raises the SDK's errors
    when the judge can't be reached: tried again on the next sweep."""
    message, run = candidate.message, candidate.run
    config = await _config(session, candidate.assistant_id, run.version_number)
    if config is None:
        return None
    cited = runner.citations(message)
    row = AnswerCheck(
        org_id=message.org_id,
        assistant_id=candidate.assistant_id,
        message_id=message.id,
        version_number=run.version_number,
        answered_at=message.created_at,
        source_ids=sorted({str(b["data_source_id"]) for b in cited if b.get("data_source_id")}),
    )
    spend: Spend
    try:
        verdict, spend = await judge_mod.judge(
            config,
            question=await review_queue.question_of(session, message),
            answer=message.content,
            expected=None,
            passages=await runner.cited_passages(session, cited),
        )
    except AssistFailed as exc:
        spend = exc.spend  # billed all the same
        row.error = _not_graded(exc)
    else:
        row.scores = verdict.scores()
        row.passed = verdict.passed(PASS_SCORE)
        row.verdict = verdict.as_dict(PASS_SCORE)
    row.cost_usd = spend.cost_usd
    session.add(row)
    session.add(
        UsageEvent(
            org_id=message.org_id,
            # The organisation's, on the assistant: under no conversation,
            # so it is never the person's who asked.
            assistant_id=candidate.assistant_id,
            kind=UsageKind.llm,
            model=spend.model,
            tokens_in=spend.tokens_in,
            tokens_out=spend.tokens_out,
            cost_usd=spend.cost_usd,
        )
    )
    await session.commit()
    return row


async def sweep_org(
    session: AsyncSession, org_id: uuid.UUID, switches: Switches, now: datetime
) -> int:
    """Check this organisation's sampled answers, up to `PER_SWEEP`, while
    the cap and the budgets allow."""
    done = 0
    stopped: set[uuid.UUID] = set()
    for candidate in await candidates(session, org_id, switches.spot_check_percent, now):
        if await spent_this_month(session, org_id, now) >= switches.spot_check_monthly_usd:
            log.info("spot_check_cap_reached", org_id=str(org_id))
            break
        if candidate.assistant_id in stopped:
            continue
        gate = await budgets.gate(session, org_id, candidate.assistant_id, now=now)
        if gate.exceeded is not None:
            stopped.add(candidate.assistant_id)
            continue
        try:
            if await check(session, candidate) is not None:
                done += 1
        except anthropic.APIError as exc:
            await session.rollback()
            log.warning("spot_check_judge_unreachable", error=type(exc).__name__)
            break
    return done


async def sweep(*, now: datetime | None = None) -> int:
    """Every organisation that turned spot checks on. Nothing on the fake model."""
    if not claude_api.real_model_allowed():
        return 0
    now = now or datetime.now(UTC)
    done = 0
    async with get_sessionmaker()() as session:
        orgs = [
            (o.id, org_settings.switches_of(o)) for o in await session.scalars(select(Organization))
        ]
        for org_id, switches in orgs:
            if switches.spot_check_percent <= 0:
                continue
            try:
                done += await sweep_org(session, org_id, switches, now)
            except Exception:
                await session.rollback()
                log.exception("spot_check_sweep_failed", org_id=str(org_id))
    return done


# --- What builders see ------------------------------------------------------


@dataclass
class Week:
    start: date
    checked: int = 0
    passed: int = 0
    #: Sampled, but the judge couldn't grade it.
    not_graded: int = 0
    #: The average of each score that applied, by dimension.
    averages: dict[str, float] = field(default_factory=dict)


@dataclass
class VersionCount:
    version_number: int | None
    checked: int = 0
    passed: int = 0


@dataclass
class FailingSource:
    data_source_id: uuid.UUID
    name: str
    answers: int


@dataclass
class Trend:
    percent: float
    weeks: list[Week]
    versions: list[VersionCount]
    failing_sources: list[FailingSource]
    #: For admins only: the monthly cap, and what is spent of it.
    monthly_usd: float | None = None
    spent_usd: float | None = None


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


async def trend(
    session: AsyncSession, assistant: Assistant, *, admin: bool, now: datetime | None = None
) -> Trend:
    """Week by week (UTC weeks from Monday), oldest first: how many answers
    were checked and passed, and the average of each score. Scores only."""
    now = now or datetime.now(UTC)
    first = _monday(now.astimezone(UTC).date()) - timedelta(weeks=WEEKS - 1)
    weeks = [Week(start=first + timedelta(weeks=i)) for i in range(WEEKS)]
    sums: list[dict[str, list[int]]] = [{} for _ in weeks]
    versions: dict[int | None, VersionCount] = {}
    failing: Counter[str] = Counter()
    rows = await session.execute(
        select(
            AnswerCheck.answered_at,
            AnswerCheck.scores,
            AnswerCheck.passed,
            AnswerCheck.version_number,
            AnswerCheck.source_ids,
        ).where(
            AnswerCheck.assistant_id == assistant.id,
            AnswerCheck.answered_at >= datetime.combine(first, time.min, tzinfo=UTC),
        )
    )
    for answered_at, scores, passed, number, source_ids in rows.tuples():
        i = (_aware(answered_at).date() - first).days // 7
        if not 0 <= i < WEEKS:
            continue
        week = weeks[i]
        if passed is None:
            week.not_graded += 1
            continue
        week.checked += 1
        count = versions.setdefault(number, VersionCount(number))
        count.checked += 1
        if passed:
            week.passed += 1
            count.passed += 1
        else:
            failing.update(source_ids or [])
        for name, score in (scores or {}).items():
            sums[i].setdefault(name, []).append(int(score))
    for week, by_name in zip(weeks, sums, strict=True):
        week.averages = {n: round(sum(v) / len(v), 2) for n, v in by_name.items()}
    switches = await org_settings.switches(session, assistant.org_id)
    out = Trend(
        percent=switches.spot_check_percent,
        weeks=weeks,
        versions=sorted(versions.values(), key=lambda v: v.version_number or 0, reverse=True),
        failing_sources=await _sources(session, assistant.id, failing),
    )
    if admin:
        out.monthly_usd = switches.spot_check_monthly_usd
        out.spent_usd = await spent_this_month(session, assistant.org_id, now)
    return out


async def _sources(
    session: AsyncSession, assistant_id: uuid.UUID, failing: Counter[str]
) -> list[FailingSource]:
    """The assistant's sources that failing answers cited most, by name."""
    ids: list[uuid.UUID] = []
    for raw, _n in failing.most_common():
        try:
            ids.append(uuid.UUID(raw))
        except ValueError:
            continue
    if not ids:
        return []
    names = dict(
        (
            await session.execute(
                select(DataSource.id, DataSource.name).where(
                    DataSource.id.in_(ids), DataSource.assistant_id == assistant_id
                )
            )
        )
        .tuples()
        .all()
    )
    return [
        FailingSource(data_source_id=i, name=names[i], answers=failing[str(i)])
        for i in ids
        if i in names
    ][:TOP_SOURCES]


@dataclass
class Failing:
    id: uuid.UUID
    answered_at: datetime
    version_number: int | None
    scores: dict[str, int]
    conversation_id: uuid.UUID


async def failing(session: AsyncSession, assistant: Assistant, *, limit: int) -> list[Failing]:
    """For admins: the answers that failed, newest first, with their scores
    and conversation (to open with a recorded reason). No text."""
    rows = await session.execute(
        select(AnswerCheck, Message.conversation_id)
        .join(Message, Message.id == AnswerCheck.message_id)
        .where(AnswerCheck.assistant_id == assistant.id, AnswerCheck.passed.is_(False))
        .order_by(AnswerCheck.answered_at.desc())
        .limit(limit)
    )
    return [
        Failing(
            id=row.id,
            answered_at=row.answered_at,
            version_number=row.version_number,
            scores=dict(row.scores or {}),
            conversation_id=conversation_id,
        )
        for row, conversation_id in rows.tuples()
    ]


__all__ = [
    "LOOKBACK",
    "PASS_SCORE",
    "PER_SWEEP",
    "WEEKS",
    "Candidate",
    "Failing",
    "Trend",
    "candidates",
    "check",
    "failing",
    "sampled",
    "spent_this_month",
    "sweep",
    "sweep_org",
    "trend",
]
