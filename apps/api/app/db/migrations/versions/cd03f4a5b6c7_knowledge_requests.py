"""Questions the knowledge couldn't answer, put to a person who can

`knowledge_requests`: a question for a member or a group (never both), from
a builder, maybe from a review-queue answer. Answered, it names the source
the answer became; declined, it says why.

Revision ID: cd03f4a5b6c7
Revises: cc02e3f4a5b6"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "cd03f4a5b6c7"
down_revision: str | None = "cc02e3f4a5b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "knowledge_requests",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("assistant_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("asked_user_id", sa.Uuid(), nullable=True),
        sa.Column("asked_group_id", sa.Uuid(), nullable=True),
        sa.Column("asked_by", sa.Uuid(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "open",
                "answered",
                "declined",
                name="knowledge_request_status",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("answer_source_id", sa.Uuid(), nullable=True),
        sa.Column("answered_by", sa.Uuid(), nullable=True),
        sa.Column("answered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("declined_reason", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_knowledge_requests_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assistant_id"],
            ["assistants.id"],
            name=op.f("fk_knowledge_requests_assistant_id_assistants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_knowledge_requests_message_id_messages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["asked_user_id"],
            ["users.id"],
            name=op.f("fk_knowledge_requests_asked_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["asked_group_id"],
            ["groups.id"],
            name=op.f("fk_knowledge_requests_asked_group_id_groups"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["asked_by"],
            ["users.id"],
            name=op.f("fk_knowledge_requests_asked_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["answer_source_id"],
            ["data_sources.id"],
            name=op.f("fk_knowledge_requests_answer_source_id_data_sources"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["answered_by"],
            ["users.id"],
            name=op.f("fk_knowledge_requests_answered_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_requests")),
    )
    with op.batch_alter_table("knowledge_requests", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_knowledge_requests_org_id"), ["org_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_knowledge_requests_assistant_id"), ["assistant_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_knowledge_requests_asked_user_id"), ["asked_user_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_knowledge_requests_asked_group_id"), ["asked_group_id"], unique=False
        )


def downgrade() -> None:
    with op.batch_alter_table("knowledge_requests", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_knowledge_requests_asked_group_id"))
        batch_op.drop_index(batch_op.f("ix_knowledge_requests_asked_user_id"))
        batch_op.drop_index(batch_op.f("ix_knowledge_requests_assistant_id"))
        batch_op.drop_index(batch_op.f("ix_knowledge_requests_org_id"))
    op.drop_table("knowledge_requests")
