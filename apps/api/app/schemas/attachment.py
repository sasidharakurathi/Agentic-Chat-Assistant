"""Screenshots in chat (Phase 9.6): what an upload returns."""

from __future__ import annotations

import uuid
from datetime import datetime

from app.schemas.common import ORMModel


class AttachmentOut(ORMModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    #: Empty until the attachment is sent with a message.
    message_id: uuid.UUID | None = None
    content_type: str
    bytes: int
    created_at: datetime
    #: "image" or "file".
    kind: str = "image"
    #: A file's name; none for a screenshot.
    filename: str | None = None
    #: A file's text was longer than is read, and was cut.
    text_cut: bool = False
    #: A password or key in the file was masked before the model saw it.
    secret_hidden: bool = False


__all__ = ["AttachmentOut"]
