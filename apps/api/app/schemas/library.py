"""The knowledge library over the API (`services.library`)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.models.rag import DataSourceStatus, DataSourceType
from app.schemas.common import ApiModel
from app.schemas.data_source import CreateTextSource, CreateUrlSource, SourceOwnerOut


class LibraryTextIn(CreateTextSource):
    pass


class LibraryUrlIn(CreateUrlSource):
    pass


LibraryItemIn = Annotated[LibraryUrlIn | LibraryTextIn, Field(discriminator="type")]


class LibraryRename(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class LibraryUseOut(ApiModel):
    """One assistant's copy of the item, and how its indexing stands."""

    assistant_id: uuid.UUID
    assistant_name: str
    data_source_id: uuid.UUID
    status: DataSourceStatus
    error: str | None = None


class LibraryItemOut(ApiModel):
    id: uuid.UUID
    type: DataSourceType
    name: str
    uri: str | None
    bytes: int | None
    everyone: bool
    group_ids: list[str]
    owner: SourceOwnerOut | None = None
    review_every_days: int | None
    reviewed_at: datetime | None
    review_due: datetime | None
    review_overdue: bool = False
    created_by_name: str | None = None
    created_at: datetime
    #: The assistants that use it, each through a copy of its own.
    used_by: list[LibraryUseOut] = Field(default_factory=list)
    #: Whether the caller may change or delete it.
    can_edit: bool = False


class LibraryDriveOut(ApiModel):
    items: list[LibraryItemOut]
    skipped: int = 0
    already: int = 0


class LibraryReindexOut(ApiModel):
    #: Copies queued to be read again.
    queued: int


AttachKind = Literal["library"]

__all__ = [
    "LibraryDriveOut",
    "LibraryItemIn",
    "LibraryItemOut",
    "LibraryReindexOut",
    "LibraryRename",
    "LibraryTextIn",
    "LibraryUrlIn",
    "LibraryUseOut",
]
