from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, computed_field, field_validator, model_validator

from app.models.rag import DataSourceStatus, DataSourceType
from app.rag.embedders import current_model
from app.schemas.common import ApiModel, ORMModel


class CreateUrlSource(BaseModel):
    type: Literal["url"] = "url"
    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2000)

    @field_validator("url")
    @classmethod
    def _web_address(cls, v: str) -> str:
        """http(s) only. The fetcher refuses anything else anyway, but the
        address is also handed back to the browser to open (`content-url`),
        where `javascript:` would run in the app's own page."""
        url = v.strip()
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("A web page address must start with http:// or https://")
        return url


class CreateTextSource(BaseModel):
    type: Literal["text"] = "text"
    name: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=200_000)


DataSourceCreate = Annotated[CreateUrlSource | CreateTextSource, Field(discriminator="type")]


class CreateDriveSources(BaseModel):
    """A Google Drive or Docs link: to a file, or to a folder of them."""

    link: str = Field(min_length=1, max_length=2000)


class DriveStatusOut(ApiModel):
    """Whether Google Drive is set up, and who to share files with."""

    enabled: bool
    #: The service account's email address: share files with it, as a Viewer.
    account: str | None = None


class IngestProgress(ApiModel):
    """Where a running ingestion is (``app.rag.progress``)."""

    stage: str
    done: int | None = None
    total: int | None = None


class RateLimitedOut(ApiModel):
    attempts: int
    retry_at: datetime


class SourceOwnerOut(ApiModel):
    """Who owns a source: a member or a group, by name."""

    kind: Literal["user", "group"]
    id: uuid.UUID
    name: str


class ConflictOut(ApiModel):
    """A fact this source states that another source contradicts."""

    other_source_id: str
    other_name: str
    this_says: str
    other_says: str
    why: str


class ConflictReportOut(ApiModel):
    """The contradiction check after its last index (`rag.conflicts`)."""

    checked_at: datetime
    #: Why it didn't run ("offline"), if it didn't.
    skipped: str | None = None
    pairs: int = 0
    found: list[ConflictOut] = Field(default_factory=list)


class IngestReportOut(ApiModel):
    """What the last ingestion did (``app.rag.ingest.IngestReport``)."""

    chunks: int = 0
    embedding_model: str = ""
    embedded: int = 0
    reused_embeddings: int = 0
    contextualized: int = 0
    reused_context: int = 0
    context_failed: int = 0
    context_skipped: str | None = None
    cost_usd: float = 0.0
    #: The scan at ingest (Phase 9.4): counts by kind, masked examples, why
    #: it was held back (empty if it wasn't), and the content's checksum.
    sensitive: dict[str, Any] | None = None
    #: Waiting out the embedding provider's rate limit: queued again for
    #: `retry_at`, after `attempts` tries (`rag.ingest.RATE_LIMIT_RETRIES`).
    rate_limited: RateLimitedOut | None = None
    conflicts: ConflictReportOut | None = None


class DataSourceSummary(ORMModel):
    id: uuid.UUID
    assistant_id: uuid.UUID
    type: DataSourceType
    name: str
    uri: str | None
    bytes: int | None
    status: DataSourceStatus
    error: str | None
    created_at: datetime
    indexed_at: datetime | None
    # What ingestion actually produced. Default 0 because that is the honest
    # answer for a source that hasn't been indexed yet — which is exactly the
    # state every create/upload/reindex response is in.
    document_count: int = 0
    chunk_count: int = 0
    ingest_report: IngestReportOut | None = None
    #: Only while the source is being processed.
    progress: IngestProgress | None = None
    #: Who may read it (Phase 9.4): everyone, or these groups.
    everyone: bool = True
    group_ids: list[str] = Field(default_factory=list)
    #: Who answers for what it says, and keeping it checked
    #: (`services.source_reviews`). `owner` and `reviewed_by_name` are
    #: filled in by the list (they need names); the rest come from the row.
    owner: SourceOwnerOut | None = None
    review_every_days: int | None = None
    reviewed_at: datetime | None = None
    reviewed_by_name: str | None = None
    review_due: datetime | None = None
    review_overdue: bool = False
    #: A Google Drive source: when the sync last found its file.
    drive_synced_at: datetime | None = None
    #: The library item this is a linked copy of (`services.library`).
    library_source_id: uuid.UUID | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_reindex(self) -> bool:
        """Indexed by an embedding model this server no longer uses (it
        switched between Voyage and the local model): found only by its
        words until it is reindexed (`rag.embedders.current_model`)."""
        model = self.ingest_report.embedding_model if self.ingest_report else ""
        return self.status is DataSourceStatus.ready and bool(model) and model != current_model()


class DriveAddOut(ApiModel):
    """What adding a Drive link made: a source for the file, or one for each
    readable file in the folder."""

    sources: list[DataSourceSummary]
    #: Files in the folder that can't be read (images, archives, ...).
    skipped: int = 0
    #: Files in the folder that were sources already.
    already: int = 0


class SourceStewardOut(ApiModel):
    """What an answer's citation shows about its source: who owns it, and
    when its content was last checked."""

    id: uuid.UUID
    owner: SourceOwnerOut | None = None
    reviewed_at: datetime | None = None
    review_due: datetime | None = None
    review_overdue: bool = False


class SourceStewardship(ApiModel):
    """Who owns a source (a member or a group, never both; neither is no
    owner), and how often its content should be reviewed (null: never)."""

    owner_user_id: uuid.UUID | None = None
    owner_group_id: uuid.UUID | None = None
    review_every_days: int | None = Field(default=None, ge=1, le=3650)

    @model_validator(mode="after")
    def _one_owner(self) -> SourceStewardship:
        if self.owner_user_id is not None and self.owner_group_id is not None:
            raise ValueError("A source is owned by a member or by a group, not both")
        return self


class SourceAccess(ApiModel):
    """Who may read a source. Nobody, if not everyone and no groups."""

    everyone: bool
    group_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)
    #: The builder confirms everyone may read what the ingest scan found in
    #: it (Phase 9.4): needed to make a source the scan flagged everyone's,
    #: and recorded in the audit log like a held source's confirmation.
    confirm_sensitive: bool = False


class ContentUrl(ApiModel):
    """Where a citation's "Open" link should point.

    ``url`` is null for a source with nothing to open — pasted text has no
    file and no address. The panel shows the snippet in that case rather than
    a dead link.
    """

    url: str | None = None
    expires_in: int = 0
    kind: Literal["file", "url", "none"] = "none"


__all__ = [
    "ContentUrl",
    "CreateDriveSources",
    "CreateTextSource",
    "CreateUrlSource",
    "DataSourceCreate",
    "DataSourceSummary",
    "DriveAddOut",
    "DriveStatusOut",
]
