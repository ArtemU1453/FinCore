"""Add server change journal and sync client cursors.

Revision ID: 0011_bidirectional_sync
Revises: 0010_receipt_category_learning
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011_bidirectional_sync"
down_revision = "0010_receipt_category_learning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in (
        "account_movements",
        "categories",
        "category_allocations",
        "exchange_rates",
        "budget_limits",
        "receipt_items",
        "receipt_item_category_rules",
    ):
        op.add_column(
            table,
            sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        )
        op.alter_column(table, "version", server_default=None)

    op.create_table(
        "sync_clients",
        sa.Column("device_id", sa.String(length=64), primary_key=True),
        sa.Column("device_name", sa.String(length=120), nullable=True),
        sa.Column("last_cursor", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "sync_changes",
        sa.Column("cursor", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=36), nullable=False),
        sa.Column("operation", sa.String(length=12), nullable=False),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sync_changes_entity_type", "sync_changes", ["entity_type"])
    op.create_index("ix_sync_changes_entity_id", "sync_changes", ["entity_id"])
    op.create_index("ix_sync_changes_cursor", "sync_changes", ["cursor"])


def downgrade() -> None:
    op.drop_index("ix_sync_changes_cursor", table_name="sync_changes")
    op.drop_index("ix_sync_changes_entity_id", table_name="sync_changes")
    op.drop_index("ix_sync_changes_entity_type", table_name="sync_changes")
    op.drop_table("sync_changes")
    op.drop_table("sync_clients")
    for table in (
        "receipt_item_category_rules",
        "receipt_items",
        "budget_limits",
        "exchange_rates",
        "category_allocations",
        "categories",
        "account_movements",
    ):
        op.drop_column(table, "version")
