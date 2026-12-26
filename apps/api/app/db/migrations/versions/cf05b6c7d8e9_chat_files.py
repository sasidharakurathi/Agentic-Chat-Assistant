"""Files in a chat

`attachments` gains what a file needs beside a screenshot: its kind, its
name, the text read from it on upload, and whether that text was cut or had
a credential masked.

Revision ID: cf05b6c7d8e9
Revises: ce04a5b6c7d8"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "cf05b6c7d8e9"
down_revision: str | None = "ce04a5b6c7d8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("attachments", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("kind", sa.String(length=10), server_default="image", nullable=False)
        )
        batch_op.add_column(sa.Column("filename", sa.String(length=255), nullable=True))
        batch_op.add_column(sa.Column("extracted_text", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("text_cut", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.add_column(
            sa.Column("secret_hidden", sa.Boolean(), server_default=sa.false(), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table("attachments", schema=None) as batch_op:
        batch_op.drop_column("secret_hidden")
        batch_op.drop_column("text_cut")
        batch_op.drop_column("extracted_text")
        batch_op.drop_column("filename")
        batch_op.drop_column("kind")
