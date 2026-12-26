"""The organisation's knowledge library

`library_sources`: a document kept once for the organisation, with who may
read it, its owner and its review interval; and
`data_sources.library_source_id`, the item an assistant's source is a linked
copy of.

Revision ID: d207d8e9f0a1
Revises: d106c7d8e9f0"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d207d8e9f0a1"
down_revision: str | None = "d106c7d8e9f0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _json() -> sa.types.TypeEngine[object]:
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "library_sources",
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column(
            "type",
            sa.Enum(
                "file",
                "url",
                "text",
                "google_drive",
                name="data_source_type",
                native_enum=False,
                length=20,
            ),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("uri", sa.Text(), nullable=True),
        sa.Column("object_key", sa.String(length=500), nullable=True),
        sa.Column("bytes", sa.Integer(), nullable=True),
        sa.Column("config", _json(), nullable=False),
        sa.Column("everyone", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("group_ids", _json(), server_default="[]", nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), nullable=True),
        sa.Column("owner_group_id", sa.Uuid(), nullable=True),
        sa.Column("review_every_days", sa.Integer(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("review_notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["org_id"],
            ["organizations.id"],
            name=op.f("fk_library_sources_org_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_user_id"],
            ["users.id"],
            name=op.f("fk_library_sources_owner_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["owner_group_id"],
            ["groups.id"],
            name=op.f("fk_library_sources_owner_group_id_groups"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name=op.f("fk_library_sources_reviewed_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_library_sources_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_library_sources")),
    )
    with op.batch_alter_table("library_sources", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_library_sources_org_id"), ["org_id"], unique=False)
    with op.batch_alter_table("data_sources", schema=None) as batch_op:
        batch_op.add_column(sa.Column("library_source_id", sa.Uuid(), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_data_sources_library_source_id"), ["library_source_id"], unique=False
        )
        batch_op.create_foreign_key(
            batch_op.f("fk_data_sources_library_source_id_library_sources"),
            "library_sources",
            ["library_source_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    with op.batch_alter_table("data_sources", schema=None) as batch_op:
        batch_op.drop_constraint(
            batch_op.f("fk_data_sources_library_source_id_library_sources"), type_="foreignkey"
        )
        batch_op.drop_index(batch_op.f("ix_data_sources_library_source_id"))
        batch_op.drop_column("library_source_id")
    with op.batch_alter_table("library_sources", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_library_sources_org_id"))
    op.drop_table("library_sources")
