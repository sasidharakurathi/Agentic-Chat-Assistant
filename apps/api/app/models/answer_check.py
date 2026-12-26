"""Spot checks of live answers: the judge's verdict on a sample of them
(`services.spot_checks`).

- **One per answer** (`message_id`, unique), whatever the sweep sees twice.
- **Goes with the conversation.** The foreign key to the answer cascades,
  so erasing a conversation (8.10) erases its check: the trend line is of
  the answers that still exist.
- **What is kept**: the scores, whether it passed, and the judge's
  rationales (`verdict`). Builders see the scores as a trend, never the
  text; a rationale is shown only on a review-queue item, whose question
  and answer the person sent (8.7).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin
from app.db.types import JSONB, TZDateTime

#: The longest error kept with a check that couldn't be graded.
ERROR_MAX = 200


class AnswerCheck(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "answer_checks"
    __table_args__ = (
        # The trend reads one assistant's checks by when the answer was given.
        Index("ix_answer_checks_assistant_answered", "assistant_id", "answered_at"),
        # The monthly cap sums an org's spend since the month began.
        Index("ix_answer_checks_org_created", "org_id", "created_at"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False
    )
    assistant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    #: The approved version that answered.
    version_number: Mapped[int | None] = mapped_column(Integer)
    #: When the answer was given: what the trend is bucketed by.
    answered_at: Mapped[datetime] = mapped_column(TZDateTime(), nullable=False)
    #: The dimensions that applied, by name, 1 to 5. Empty when not graded.
    scores: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False, default=dict)
    #: Every applicable score at or above the pass score; null when not graded.
    passed: Mapped[bool | None] = mapped_column(Boolean)
    #: The judge's verdict with its rationales. Never listed: see above.
    verdict: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    #: The sources the answer cited, for "what failing answers cited".
    source_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    #: Why it wasn't graded: the judge declined, or its verdict was cut off.
    error: Mapped[str | None] = mapped_column(String(ERROR_MAX))
    cost_usd: Mapped[float] = mapped_column(Numeric(12, 6), nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), server_default=func.now(), nullable=False
    )


__all__ = ["ERROR_MAX", "AnswerCheck"]
