"""Questions put to a person who can answer them (`services.knowledge_requests`)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from app.schemas.common import ApiModel

MAX_QUESTION_CHARS = 2_000
MAX_ANSWER_CHARS = 50_000


class KnowledgeRequestIn(ApiModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    #: The review-queue answer it came from, if it did.
    message_id: uuid.UUID | None = None
    #: Who is asked: a member or a group, never both.
    asked_user_id: uuid.UUID | None = None
    asked_group_id: uuid.UUID | None = None
    note: str = Field(default="", max_length=2_000)

    @model_validator(mode="after")
    def _one_person(self) -> KnowledgeRequestIn:
        if (self.asked_user_id is None) == (self.asked_group_id is None):
            raise ValueError("Ask one member or one group")
        if not self.question.strip():
            raise ValueError("Write the question")
        return self


class KnowledgeAnswerIn(ApiModel):
    text: str = Field(min_length=1, max_length=MAX_ANSWER_CHARS)


class KnowledgeDeclineIn(ApiModel):
    reason: str = Field(min_length=1, max_length=1_000)


class KnowledgeRequestOut(ApiModel):
    id: uuid.UUID
    assistant_id: uuid.UUID
    assistant_name: str
    question: str
    note: str
    #: Who was asked, by name: a member or a group.
    asked_kind: Literal["user", "group"] | None = None
    asked_name: str | None = None
    asked_by_name: str | None = None
    status: Literal["open", "answered", "declined"]
    answer_source_id: uuid.UUID | None = None
    answered_by_name: str | None = None
    answered_at: datetime | None = None
    declined_reason: str = ""
    created_at: datetime


__all__ = [
    "KnowledgeAnswerIn",
    "KnowledgeDeclineIn",
    "KnowledgeRequestIn",
    "KnowledgeRequestOut",
]
