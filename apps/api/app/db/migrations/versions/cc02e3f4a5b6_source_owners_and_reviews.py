"""Who owns each knowledge source, and when it is next reviewed

`data_sources` gains an owner (a member or a group, never both), how often
its content should be checked (`review_every_days`, null for never), and
the last check: when and by whom. `review_notified_at` keeps the daily
sweep from emailing the owner more than once a cycle.

Revision ID: cc02e3f4a5b6
Revises: cb01d2e3f4a5"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "cc02e3f4a5b6"
down_revision: str | None = "cb01d2e3f4a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("data_sources", schema=None) as batch_op:
        batch_op.add_column(sa.Column("owner_user_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("owner_group_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("review_every_days", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("reviewed_by", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column("review_notified_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_data_sources_owner_user_id_users"),
            "users",
            ["owner_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_data_sources_owner_group_id_groups"),
            "groups",
            ["owner_group_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_data_sources_reviewed_by_users"),
            "users",
            ["reviewed_by"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("data_sources", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_data_sources_reviewed_by_users"), type_="foreignkey"
        )
        batch_op.drop_constraint(
            batch_op.f("fk_data_sources_owner_group_id_groups"), type_="foreignkey"
        )
        batch_op.drop_constraint(
            batch_op.f("fk_data_sources_owner_user_id_users"), type_="foreignkey"
        )
        batch_op.drop_column("review_notified_at")
        batch_op.drop_column("reviewed_by")
        batch_op.drop_column("reviewed_at")
        batch_op.drop_column("review_every_days")
        batch_op.drop_column("owner_group_id")
        batch_op.drop_column("owner_user_id")
