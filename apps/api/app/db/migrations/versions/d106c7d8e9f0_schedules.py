"""Scheduled assistants

`schedules`: a question an assistant is asked on a timetable, for its
creator or each member of a group; and `conversations.schedule_id`, the
schedule a conversation was started by.

Revision ID: d106c7d8e9f0
Revises: cf05b6c7d8e9"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d106c7d8e9f0"
down_revision: str | None = "cf05b6c7d8e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "schedules",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("assistant_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column(
            "cadence",
            sa.Enum(
                "daily",
                "weekdays",
                "weekly",
                name="schedule_cadence",
                native_enum=False,
                length=10,
            ),
            nullable=False,
        ),
        sa.Column("weekday", sa.Integer(), nullable=True),
        sa.Column("at", sa.String(length=5), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column(
            "audience",
            sa.Enum("me", "group", name="schedule_audience", native_enum=False, length=10),
            nullable=False,
        ),
        sa.Column("group_id", sa.Uuid(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(length=20), nullable=True),
        sa.Column("last_note", sa.String(length=300), nullable=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_schedules_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["assistant_id"],
            ["assistants.id"],
            name=op.f("fk_schedules_assistant_id_assistants"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_schedules_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["groups.id"],
            name=op.f("fk_schedules_group_id_groups"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedules")),
    )
    with op.batch_alter_table("schedules", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_schedules_org_id"), ["org_id"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_schedules_assistant_id"), ["assistant_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_schedules_created_by"), ["created_by"], unique=False)
        batch_op.create_index(batch_op.f("ix_schedules_group_id"), ["group_id"], unique=False)
        batch_op.create_index("ix_schedules_due", ["enabled", "next_run_at"], unique=False)
    with op.batch_alter_table("conversations", schema=None) as batch_op:
        batch_op.add_column(sa.Column("schedule_id", sa.Uuid(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_conversations_schedule_id"), ["schedule_id"], unique=False
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_conversations_schedule_id_schedules"),
            "schedules",
            ["schedule_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("conversations", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_conversations_schedule_id_schedules"), type_="foreignkey"
        )
        batch_op.drop_index(batch_op.f("ix_conversations_schedule_id"))
        batch_op.drop_column("schedule_id")
    with op.batch_alter_table("schedules", schema=None) as batch_op:
        batch_op.drop_index("ix_schedules_due")
        batch_op.drop_index(batch_op.f("ix_schedules_group_id"))
        batch_op.drop_index(batch_op.f("ix_schedules_created_by"))
        batch_op.drop_index(batch_op.f("ix_schedules_assistant_id"))
        batch_op.drop_index(batch_op.f("ix_schedules_org_id"))
    op.drop_table("schedules")
