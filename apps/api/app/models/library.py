"""The organisation's knowledge library (`services.library`): a document kept
once and used by many assistants.

A library item holds the content (a file, a web page, pasted text or a
Google Drive file), who may read it, its owner and its review interval. An
assistant uses it through a **linked copy**: an ordinary source of that
assistant (`DataSource.library_source_id`) with the item's content and
settings, indexed into that assistant like any other. Every guarantee an
assistant has rests on its sources being its own (an approved version's
frozen documents, retrieval by assistant, deletes refused while a live
version answers from a source), and a copy keeps them all. What the library
adds is keeping the copies in step with the item.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin
from app.db.types import JSONB, TZDateTime
from app.models.rag import DataSourceType


class LibrarySource(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "library_sources"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    type: Mapped[DataSourceType] = mapped_column(
        SAEnum(DataSourceType, name="data_source_type", native_enum=False, length=20),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    #: A web page's address, or a Drive file's link.
    uri: Mapped[str | None] = mapped_column(Text)
    #: A file's object in storage. Its copies point at the same object; only
    #: deleting the item deletes it.
    object_key: Mapped[str | None] = mapped_column(String(500))
    bytes: Mapped[int | None] = mapped_column(Integer)
    #: As a source's: pasted text, a file's type, a Drive file's id.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    #: Who may read it, as a source's (Phase 9.4): its copies get the same.
    everyone: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    group_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    #: Who answers for it, and keeping it checked (`services.source_reviews`).
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    owner_group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("groups.id", ondelete="SET NULL")
    )
    review_every_days: Mapped[int | None] = mapped_column(Integer)
    reviewed_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    review_notified_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), server_default=func.now(), nullable=False
    )

    @property
    def review_due(self) -> datetime | None:
        """When its next review is due: an interval after the last one, or
        after it was added."""
        if self.review_every_days is None:
            return None
        base = self.reviewed_at or self.created_at
        if base is None:
            return None
        return base + timedelta(days=self.review_every_days)


__all__ = ["LibrarySource"]
