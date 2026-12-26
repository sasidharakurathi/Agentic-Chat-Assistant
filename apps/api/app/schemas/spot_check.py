"""Spot checks of live answers over the API (`services.spot_checks`)."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from app.schemas.common import ApiModel


class SpotCheckWeekOut(ApiModel):
    #: The UTC Monday the week starts on.
    week_start: date
    checked: int
    passed: int
    #: Sampled, but the judge couldn't grade it.
    not_graded: int
    #: The average of each score that applied, 1 to 5, by dimension.
    averages: dict[str, float]


class SpotCheckVersionOut(ApiModel):
    version_number: int | None
    checked: int
    passed: int


class FailingSourceOut(ApiModel):
    data_source_id: uuid.UUID
    name: str
    #: Failing answers that cited it.
    answers: int


class SpotCheckTrendOut(ApiModel):
    """Scores only: never a question, an answer or the judge's reasons."""

    #: The share of live answers checked; 0 when spot checks are off.
    percent: float
    #: An answer passes when every score that applied is at least this.
    pass_score: int
    weeks: list[SpotCheckWeekOut]
    versions: list[SpotCheckVersionOut]
    failing_sources: list[FailingSourceOut]
    #: For admins only: the monthly cap, and what is spent of it this month.
    monthly_usd: float | None = None
    spent_usd: float | None = None


class FailingCheckOut(ApiModel):
    """An answer that failed, for admins: scores and its conversation, to
    open with a recorded reason. No text."""

    id: uuid.UUID
    answered_at: datetime
    version_number: int | None
    scores: dict[str, int]
    conversation_id: uuid.UUID


__all__ = [
    "FailingCheckOut",
    "FailingSourceOut",
    "SpotCheckTrendOut",
    "SpotCheckVersionOut",
    "SpotCheckWeekOut",
]
