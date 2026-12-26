"""What settings each document was cut with

`documents.index_settings` is a digest of the chunk size, overlap and
contextual-notes setting a document was indexed with, and part of its id.
A reindex with other settings now makes a new copy, so the copy a version
was approved with is kept as it was instead of being re-cut in place with
draft settings. Null for documents indexed before this.

Revision ID: cb01d2e3f4a5
Revises: ca03b4c5d6e7"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "cb01d2e3f4a5"
down_revision: str | None = "ca03b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("documents", schema=None) as batch_op:
        batch_op.add_column(sa.Column("index_settings", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("documents", schema=None) as batch_op:
        batch_op.drop_column("index_settings")
