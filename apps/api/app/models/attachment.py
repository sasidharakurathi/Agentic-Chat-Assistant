"""A screenshot or a file attached to a chat message (Phase 9.6; files:
`services.attachments`).

Uploaded first, into the conversation, then sent with a message: until
then `message_id` is empty, and once it is set the attachment is used and
cannot be sent again. The image itself is in object storage under
`object_key`; erasing the conversation removes the object too
(`services/retention.purge`). A file's text, read once on upload, is kept
on the row (`extracted_text`) and goes with the conversation the same way.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, false, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, UUIDPrimaryKeyMixin
from app.db.types import TZDateTime


class Attachment(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "attachments"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    #: The message it was sent with; empty until then.
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), index=True
    )
    object_key: Mapped[str] = mapped_column(String(500), nullable=False)
    #: Decided from the bytes at upload, never the browser's claim.
    content_type: Mapped[str] = mapped_column(String(255), nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    #: "image" (a screenshot, shown to the model as itself) or "file" (a
    #: document, given to the model as its text).
    kind: Mapped[str] = mapped_column(
        String(10), nullable=False, default="image", server_default="image"
    )
    #: A file's name as the person picked it, tidied; none for a screenshot.
    filename: Mapped[str | None] = mapped_column(String(255))
    #: A file's text, read on upload, with any credential in it masked.
    extracted_text: Mapped[str | None] = mapped_column(Text)
    #: Whether the text was longer than is read, and was cut.
    text_cut: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    #: Whether a password or key in the file was masked.
    secret_hidden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    created_at: Mapped[datetime] = mapped_column(
        TZDateTime(),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )


__all__ = ["Attachment"]
