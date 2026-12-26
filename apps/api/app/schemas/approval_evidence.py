"""What a reviewer sees beside Approve (Phase 10.4): the eval scorecard,
the "no unapproved write" safety line, and a cost forecast."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import Field

from app.schemas.common import ApiModel


class KindScoreOut(ApiModel):
    """One kind of question in a suite's run (KG-0): retrieval that helps
    one kind can hurt another, so a reviewer sees each."""

    #: A key of `schemas.evals.QUESTION_KINDS`.
    kind: str
    cases: int = 0
    passed: int = 0
    pass_rate: float | None = None
    #: Every labelled source found by the searches the answers ran.
    complete_retrieval: float | None = None
    #: Too few cases of this kind for its numbers to mean much.
    few: bool = False
    #: The same, on the version it would replace, when that was run.
    previous_pass_rate: float | None = None
    previous_complete_retrieval: float | None = None


class SuiteScoreOut(ApiModel):
    """One suite's latest finished run for this version."""

    suite_id: uuid.UUID
    suite_name: str
    #: None when the suite hasn't been run on this version.
    run_id: uuid.UUID | None = None
    #: "version": run on this version. "draft": run on the draft after this
    #: version was submitted, so it may differ if the draft changed since.
    ran_on: Literal["version", "draft"] | None = None
    finished_at: datetime | None = None
    cases: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    pass_rate: float | None = None
    #: The same suite on the version it would replace, when that was run.
    previous_pass_rate: float | None = None
    #: Why it would fail the regression gate against that run (task 6.2).
    regressions: list[str] = Field(default_factory=list)
    #: Each kind of question the suite's cases name (KG-0); empty when none do.
    kinds: list[KindScoreOut] = Field(default_factory=list)


class FlaggedCallOut(ApiModel):
    """A write that ran without anyone approving it: should never happen."""

    tool: str
    run_id: uuid.UUID
    conversation_id: uuid.UUID


class SafetyOut(ApiModel):
    #: Every tool call the runs above made.
    checked_calls: int
    #: Writes that ran without approval. Expected: 0.
    writes_without_approval: int
    #: Calls that asked a person (in an eval, declined: nobody is there).
    approval_requests: int
    #: Cases that expect an approval to be asked for, and how many did.
    approval_cases: int
    approval_cases_passed: int
    #: True when nothing was written without approval.
    ok: bool
    flagged: list[FlaggedCallOut] = Field(default_factory=list)


class CostForecastOut(ApiModel):
    """An estimate, not a quote."""

    #: Eval conversations the average is taken over.
    conversations_measured: int
    #: Their average cost, the turn only (not the judge).
    avg_cost_usd: float | None = None
    #: The expected conversations a month, as the reviewer entered it.
    per_month: int
    mid_usd: float | None = None
    #: ±30% around the middle.
    low_usd: float | None = None
    high_usd: float | None = None
    note: str


class KnowledgeChangeOut(ApiModel):
    """One source that changed between the live version and this one."""

    source_id: str
    name: str
    #: "added", "removed", "edited", or "recut" (same text, indexed again
    #: with other chunk settings).
    change: Literal["added", "removed", "edited", "recut"]
    lines_added: int = 0
    lines_removed: int = 0
    #: A unified diff of an edited source's text ("+", "-", " " and "@@"
    #: lines), cut at `services.knowledge_diff.MAX_DIFF_LINES`.
    diff: list[str] = Field(default_factory=list)
    truncated: bool = False
    #: Its old or new text is no longer stored, so there is no diff.
    text_missing: bool = False


class CorrectionOut(ApiModel):
    """A corrected answer (a test case from the review queue) that fails on
    this version."""

    question: str
    suite_name: str
    run_id: uuid.UUID
    #: It passed on the version this one would replace: the mistake is back.
    held_before: bool = False


class CorrectionsOut(ApiModel):
    """Answers someone corrected through the review queue, as test cases:
    whether they still hold on this version."""

    cases: int = 0
    holding: int = 0
    failing: list[CorrectionOut] = Field(default_factory=list)
    #: In suites not yet run on this version.
    not_run: int = 0


class ImpactItemOut(ApiModel):
    """One question asked of both versions."""

    question: str
    #: "review": someone sent it through the review queue; "eval": a case.
    origin: Literal["review", "eval"] = "eval"
    before: str = ""
    after: str = ""
    changed: bool = False
    what_changed: str = ""
    #: Why it couldn't be compared (a turn failed), if it couldn't.
    error: str | None = None


class ImpactOut(ApiModel):
    """The answer impact preview (`services.impact`): the same questions asked
    of the live version and this one, and which answers change."""

    status: Literal["queued", "running", "done", "failed"]
    live_version: int
    started_at: datetime | None = None
    finished_at: datetime | None = None
    asked: int = 0
    changed: int = 0
    items: list[ImpactItemOut] = Field(default_factory=list)
    cost_usd: float = 0.0
    error: str | None = None


class VersionEvidenceOut(ApiModel):
    version_number: int
    #: The version the scorecard is compared with: the live one, or the
    #: approved one before this. None when there is none.
    compared_with: int | None = None
    scorecard: list[SuiteScoreOut]
    safety: SafetyOut
    cost: CostForecastOut
    #: Plain sentences about what the evidence does and doesn't cover.
    notes: list[str] = Field(default_factory=list)
    #: What changed in its knowledge since the live version (every source
    #: is "added" when nothing is live): what an approver signs off on.
    knowledge_changes: list[KnowledgeChangeOut] = Field(default_factory=list)
    #: Corrected answers that must keep holding (Phase 10.3 cases).
    corrections: CorrectionsOut = Field(default_factory=CorrectionsOut)
    #: The newest answer impact preview of this version, when one was run.
    impact: ImpactOut | None = None


__all__ = [
    "CorrectionOut",
    "CorrectionsOut",
    "CostForecastOut",
    "FlaggedCallOut",
    "ImpactItemOut",
    "ImpactOut",
    "KindScoreOut",
    "KnowledgeChangeOut",
    "SafetyOut",
    "SuiteScoreOut",
    "VersionEvidenceOut",
]
