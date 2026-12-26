"""Spot checks of live answers

`answer_checks`: the judge's verdict on a sample of live answers, one per
answer, erased with its conversation. The scores feed the assistant's trend
line; the rationales stay out of every listing.

Revision ID: ce04a5b6c7d8
Revises: cd03f4a5b6c7"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "ce04a5b6c7d8"
down_revision: str | None = "cd03f4a5b6c7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json() -> sa.types.TypeEngine[object]:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "answer_checks",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("assistant_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scores", _json(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=True),
        sa.Column("verdict", _json(), nullable=True),
        sa.Column("source_ids", _json(), nullable=False),
        sa.Column("error", sa.String(length=200), nullable=True),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_answer_checks_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assistant_id"],
            ["assistants.id"],
            name=op.f("fk_answer_checks_assistant_id_assistants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_answer_checks_message_id_messages"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_answer_checks")),
        sa.UniqueConstraint("message_id", name=op.f("uq_answer_checks_message_id")),
    )
    with op.batch_alter_table("answer_checks", schema=None) as batch_op:
        batch_op.create_index(
            "ix_answer_checks_assistant_answered", ["assistant_id", "answered_at"], unique=False
        )
        batch_op.create_index(
            "ix_answer_checks_org_created", ["org_id", "created_at"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("answer_checks", schema=None) as batch_op:
        batch_op.drop_index("ix_answer_checks_org_created")
        batch_op.drop_index("ix_answer_checks_assistant_answered")
    op.drop_table("answer_checks")
