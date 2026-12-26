"""Knowledge base domain model: data_sources -> documents -> chunks.

A data source is what the user adds (a file, a URL, pasted text). Ingestion
(task 2.5) parses it into one or more documents, then splits each document
into chunks — the actual retrieval unit, each carrying its own embedding and
full-text vector.
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin
from app.db.types import JSONB, TSV, Embedding, TZDateTime
from app.rag import EMBEDDING_DIM


class DataSourceType(enum.StrEnum):
    file = "file"
    url = "url"
    text = "text"
    #: A file in Google Drive, kept in sync (`services.drive_sources`).
    google_drive = "google_drive"


class DataSourceStatus(enum.StrEnum):
    pending = "pending"
    processing = "processing"
    ready = "ready"
    error = "error"
    #: Not indexed until its builder decides (Phase 9.4): it holds
    #: credentials or identity numbers and everyone could read it.
    held = "held"


class DataSource(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "data_sources"

    assistant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    type: Mapped[DataSourceType] = mapped_column(
        SAEnum(DataSourceType, name="data_source_type", native_enum=False, length=20),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # file: MinIO object key (below). url: the source URL. text: unused (raw
    # text is stored on the one Document this source produces).
    uri: Mapped[str | None] = mapped_column(Text)
    object_key: Mapped[str | None] = mapped_column(String(500))
    bytes: Mapped[int | None] = mapped_column(Integer)
    checksum: Mapped[str | None] = mapped_column(String(128))
    status: Mapped[DataSourceStatus] = mapped_column(
        SAEnum(DataSourceStatus, name="data_source_status", native_enum=False, length=20),
        nullable=False,
        default=DataSourceStatus.pending,
    )
    error: Mapped[str | None] = mapped_column(Text)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), server_default=func.now(), nullable=False
    )
    indexed_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    #: What the last ingestion did: chunks, reuse, context coverage, cost.
    #: See `app.rag.ingest.IngestReport`.
    ingest_report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    #: Who may read it (Phase 9.4, plan D6). Deny by default: no groups and
    #: not `everyone` is nobody, and a deleted group's id simply matches no
    #: one. Sources from before 9.4 are everyone's, as they were.
    everyone: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    group_ids: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default="[]"
    )
    #: The content its builder confirmed everyone may read despite the scan
    #: (`rag.sensitivity`): new content is scanned and asked about again.
    sensitive_confirmed_checksum: Mapped[str | None] = mapped_column(String(128))
    #: Who answers for what it says: a member, or a group, never both
    #: (`services.source_reviews`). Shown on the Sources list and on every
    #: citation, so an employee knows whose word an answer rests on.
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    owner_group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("groups.id", ondelete="SET NULL")
    )
    #: How often its content should be checked; None for never. A review is
    #: due that many days after the last one (or the last index).
    review_every_days: Mapped[int | None] = mapped_column(Integer)
    reviewed_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    #: When the owner was last told a review is due: once a cycle.
    review_notified_at: Mapped[datetime | None] = mapped_column(TZDateTime())
    #: The library item this is a linked copy of (`services.library`): its
    #: content, access, owner and review come from the item and are changed
    #: there. Null for an assistant's own source.
    library_source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("library_sources.id", ondelete="SET NULL"), index=True
    )

    @property
    def drive_synced_at(self) -> datetime | None:
        """When the Drive sync last found its file (`services.drive_sources`)."""
        raw = (self.config or {}).get("drive_checked_at")
        if not raw:
            return None
        try:
            return datetime.fromisoformat(str(raw))
        except ValueError:
            return None

    @property
    def review_due(self) -> datetime | None:
        """When its next review is due: an interval after the last review,
        or after the last index if it was never reviewed. None without an
        interval."""
        if not self.review_every_days:
            return None
        since = self.reviewed_at or self.indexed_at or self.created_at
        return since + timedelta(days=self.review_every_days) if since else None

    @property
    def review_overdue(self) -> bool:
        due = self.review_due
        return due is not None and datetime.now(UTC) >= due


class Document(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "documents"

    data_source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("data_sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assistant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    source_uri: Mapped[str | None] = mapped_column(Text)
    mime: Mapped[str | None] = mapped_column(String(120))
    page_count: Mapped[int | None] = mapped_column(Integer)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    checksum: Mapped[str | None] = mapped_column(String(128))
    #: A digest of the settings it was cut with: chunk size, overlap and
    #: contextual notes (`ingest.index_settings`). Part of its id, so a
    #: reindex with other settings makes a new copy and the one a version
    #: was approved with is kept as it was. Null for one indexed before.
    index_settings: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), server_default=func.now(), nullable=False
    )
    #: Replaced by a newer index of its source, but kept because a version
    #: still uses it (Phase 7b.1): Chat goes on answering from the copy an
    #: admin approved, while previews see only current documents. Removed
    #: once no submitted or approved version names it.
    superseded_at: Mapped[datetime | None] = mapped_column(TZDateTime())


def _postgres_only(index: Index) -> Index:
    """An index that exists only on Postgres (F-7).

    The HNSW and GIN indexes need pgvector / tsvector, which SQLite (the
    offline unit tier) does not have. They were created with raw SQL in the
    migration and never declared here, so the models and the database
    disagreed: `alembic check` failed, and the next autogenerate would have
    written `drop_index` for both — silently turning every retrieval into a
    sequential scan. Declaring them makes the model the single source of
    truth again. `ddl_if` keeps `create_all` from building them on SQLite;
    the `info` tag lets `migrations/env.py` skip them when comparing there.
    """
    index.info["only_on"] = "postgresql"
    return index.ddl_if(dialect="postgresql")


class Chunk(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "chunks"
    __table_args__ = (
        _postgres_only(
            Index(
                "ix_chunks_embedding_hnsw",
                "embedding",
                postgresql_using="hnsw",
                postgresql_ops={"embedding": "vector_cosine_ops"},
            )
        ),
        _postgres_only(Index("ix_chunks_tsv_gin", "tsv", postgresql_using="gin")),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    assistant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("assistants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # Contextual-retrieval prefix (task 2.6) — a short LLM-generated blurb
    # situating this chunk within its document, prepended before embedding.
    context_prefix: Mapped[str | None] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunk_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )
    embedding: Mapped[list[float] | None] = mapped_column(Embedding(EMBEDDING_DIM))
    tsv: Mapped[str | None] = mapped_column(TSV)
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(), server_default=func.now(), nullable=False
    )


__all__ = [
    "Chunk",
    "DataSource",
    "DataSourceStatus",
    "DataSourceType",
    "Document",
]
