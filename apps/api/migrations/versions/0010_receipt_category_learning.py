"""Add learned receipt item category rules.

Revision ID: 0010_receipt_category_learning
Revises: 0009_receipt_ai
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010_receipt_category_learning"
down_revision = "0009_receipt_ai"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "receipt_items",
        sa.Column("category_source", sa.String(length=16), nullable=True),
    )
    op.create_check_constraint(
        "ck_receipt_item_category_source",
        "receipt_items",
        "category_source IS NULL OR category_source IN ('ai', 'user', 'rule')",
    )
    op.create_table(
        "receipt_item_category_rules",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name_key", sa.String(length=240), nullable=False),
        sa.Column(
            "merchant_key",
            sa.String(length=160),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("category_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "confirmation_count",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["category_id"], ["categories.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint(
            "name_key", "merchant_key", name="uq_receipt_category_rule_name_merchant"
        ),
        sa.CheckConstraint(
            "confirmation_count > 0", name="ck_receipt_category_rule_confirmation_count"
        ),
    )
    op.create_index(
        "ix_receipt_category_rule_lookup",
        "receipt_item_category_rules",
        ["merchant_key", "name_key"],
    )


def downgrade() -> None:
    op.drop_index("ix_receipt_category_rule_lookup", table_name="receipt_item_category_rules")
    op.drop_table("receipt_item_category_rules")
    op.drop_constraint(
        "ck_receipt_item_category_source", "receipt_items", type_="check"
    )
    op.drop_column("receipt_items", "category_source")
