"""Room for a file's full media type

`attachments.content_type` was sized for image types (`image/png`). A Word
document's type is 71 characters and an Excel workbook's 65, so every such
upload failed. 255 holds any registered type (RFC 6838: 127 each side).

Revision ID: d308e9f0a1b2
Revises: d207d8e9f0a1"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d308e9f0a1b2"
down_revision: str | None = "d207d8e9f0a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("attachments", schema=None) as batch_op:
        batch_op.alter_column(
            "content_type",
            existing_type=sa.String(length=50),
            type_=sa.String(length=255),
            existing_nullable=False,
        )


def downgrade() -> None:
    with op.batch_alter_table("attachments", schema=None) as batch_op:
        batch_op.alter_column(
            "content_type",
            existing_type=sa.String(length=255),
            type_=sa.String(length=50),
            existing_nullable=False,
        )
