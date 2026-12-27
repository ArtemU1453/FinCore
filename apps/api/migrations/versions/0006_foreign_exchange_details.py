"""Persist exact amounts and effective rate for foreign exchange transactions.

Revision ID: 0006_foreign_exchange_details
Revises: 0005_exchange_rate_metadata
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_foreign_exchange_details"
down_revision = "0005_exchange_rate_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "foreign_exchange_details",
        sa.Column("transaction_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("source_currency", sa.String(length=3), nullable=False),
        sa.Column("target_currency", sa.String(length=3), nullable=False),
        sa.Column("source_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("target_amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("rate", sa.Numeric(24, 12), nullable=False),
        sa.Column("fee_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("fee_currency", sa.String(length=3), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_currency"], ["currencies.code"]),
        sa.ForeignKeyConstraint(["target_currency"], ["currencies.code"]),
        sa.ForeignKeyConstraint(["fee_currency"], ["currencies.code"]),
        sa.CheckConstraint("source_amount_minor > 0", name="ck_fx_source_amount_positive"),
        sa.CheckConstraint("target_amount_minor > 0", name="ck_fx_target_amount_positive"),
        sa.CheckConstraint("fee_minor >= 0", name="ck_fx_fee_nonnegative"),
        sa.CheckConstraint("rate > 0", name="ck_fx_rate_positive"),
        sa.CheckConstraint("source_currency <> target_currency", name="ck_fx_distinct_currencies"),
        sa.PrimaryKeyConstraint("transaction_id"),
    )


def downgrade() -> None:
    op.drop_table("foreign_exchange_details")
