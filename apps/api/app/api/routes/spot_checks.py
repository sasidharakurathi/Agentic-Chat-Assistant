"""Spot checks of live answers (`services.spot_checks`): the trend for an
assistant's builders, scores only; the failing answers for its admins."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import AdminAssistantCtx, EditableAssistantCtx, SessionDep
from app.models.enums import MemberRole
from app.schemas.spot_check import (
    FailingCheckOut,
    FailingSourceOut,
    SpotCheckTrendOut,
    SpotCheckVersionOut,
    SpotCheckWeekOut,
)
from app.services import spot_checks

router = APIRouter(prefix="/assistants", tags=["spot checks"])


@router.get("/{assistant_id}/spot-checks", response_model=SpotCheckTrendOut)
async def spot_check_trend(ctx: EditableAssistantCtx, session: SessionDep) -> SpotCheckTrendOut:
    """How its live answers score with the judge, week by week (UTC weeks
    from Monday, the last twelve): how many were checked and passed, the
    average of each score, and the sources failing answers cited. Never a
    question, an answer or a rationale. Admins also get the monthly cap and
    what is spent of it."""
    admin = ctx.membership.role.satisfies(MemberRole.admin)
    out = await spot_checks.trend(session, ctx.assistant, admin=admin)
    return SpotCheckTrendOut(
        percent=out.percent,
        pass_score=spot_checks.PASS_SCORE,
        weeks=[
            SpotCheckWeekOut(
                week_start=w.start,
                checked=w.checked,
                passed=w.passed,
                not_graded=w.not_graded,
                averages=w.averages,
            )
            for w in out.weeks
        ],
        versions=[SpotCheckVersionOut(**vars(v)) for v in out.versions],
        failing_sources=[FailingSourceOut(**vars(s)) for s in out.failing_sources],
        monthly_usd=out.monthly_usd,
        spent_usd=out.spent_usd,
    )


@router.get("/{assistant_id}/spot-checks/failing", response_model=list[FailingCheckOut])
async def failing_spot_checks(
    ctx: AdminAssistantCtx,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[FailingCheckOut]:
    """For admins: the answers that failed, newest first, with their scores
    and conversation, to open with a recorded reason. No text."""
    rows = await spot_checks.failing(session, ctx.assistant, limit=limit)
    return [FailingCheckOut(**vars(r)) for r in rows]


__all__ = ["router"]
