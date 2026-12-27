"""Add explicit foreign exchange transaction details.

Revision ID: 0006_fx_exchange_fields
Revises: 0005_exchange_rate_metadata
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0006_fx_exchange_fields"
down_revision = "0005_exchange_rate_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "transactions",
        sa.Column("exchange_source_amount_minor", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "transactions",
        sa.Column("exchange_target_amount_minor", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "transactions",
        sa.Column("exchange_rate", sa.Numeric(24, 12), nullable=True),
    )
    op.add_column(
        "transactions",
        sa.Column("exchange_fee_minor", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(
        "transactions",
        sa.Column(
            "exchange_fee_currency_code",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_transaction_exchange_fee_nonnegative",
        "transactions",
        "exchange_fee_minor >= 0",
    )
    op.create_check_constraint(
        "ck_transaction_fx_exchange_fields",
        "transactions",
        "transaction_type != 'fx_exchange' OR ("
        "exchange_source_amount_minor IS NOT NULL AND exchange_source_amount_minor > 0 "
        "AND exchange_target_amount_minor IS NOT NULL AND exchange_target_amount_minor > 0 "
        "AND exchange_rate IS NOT NULL AND exchange_rate > 0 "
        "AND exchange_fee_currency_code IS NOT NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_transaction_fx_exchange_fields", "transactions", type_="check")
    op.drop_constraint("ck_transaction_exchange_fee_nonnegative", "transactions", type_="check")
    op.drop_column("transactions", "exchange_fee_currency_code")
    op.drop_column("transactions", "exchange_fee_minor")
    op.drop_column("transactions", "exchange_rate")
    op.drop_column("transactions", "exchange_target_amount_minor")
    op.drop_column("transactions", "exchange_source_amount_minor")
