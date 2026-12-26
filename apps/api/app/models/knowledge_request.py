"""A question the knowledge couldn't answer, put to a person who can
(`services.knowledge_requests`).

A builder sends a review-queue question (or one they type) to a member or a
group. Their answer becomes a source they own on the assistant, and reaches
Chat through the next approved version, like any other knowledge.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import Enum as SAEnum
from sqlalchemy import ForeignKey, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin
from app.db.types import TZDateTime


class KnowledgeRequestStatus(enum.StrEnum):
    open = "open"
    #: Answered: the answer is a source on the assistant.
    answered = "answered"
    #: Not theirs to answer, with a reason.
    declined = "declined"


class KnowledgeRequest(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "knowledge_requests"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assistant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    #: The answer in the review queue it came from, if it did.
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL")
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    #: What the builder adds for the person asked.
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: Who is asked: a member or a group, never both.
    asked_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    asked_group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("groups.id", ondelete="SET NULL"), index=True
    )
    asked_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    status: Mapped[KnowledgeRequestStatus] = mapped_column(
        SAEnum(
            KnowledgeRequestStatus, name="knowledge_request_status", native_enum=False, length=20
        ),
        nullable=False,
        default=KnowledgeRequestStatus.open,
    )
    #: The source the answer became.
    answer_source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("data_sources.id", ondelete="SET NULL")
    )
    answered_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    answered_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    declined_reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), server_default=func.now(), nullable=False
    )


__all__ = ["KnowledgeRequest", "KnowledgeRequestStatus"]
