"""Initial FinCore ledger schema.

Revision ID: 0001_initial_ledger
Revises:
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial_ledger"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "currencies",
        sa.Column("code", sa.String(length=3), primary_key=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("symbol_key", sa.String(length=32), nullable=False),
        sa.Column("minor_units", sa.SmallInteger(), nullable=False, server_default="2"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.CheckConstraint("minor_units >= 0 AND minor_units <= 6", name="ck_currency_minor_units"),
    )
    op.create_table(
        "accounts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("account_type", sa.String(length=16), nullable=False),
        sa.Column(
            "currency_code",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=False,
        ),
        sa.Column("opening_balance_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("opening_date", sa.Date(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.Text()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        sa.CheckConstraint(
            "account_type IN ('bank', 'cash', 'card', 'savings', 'other')",
            name="ck_account_type",
        ),
    )
    op.create_table(
        "transactions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("transaction_type", sa.String(length=20), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False, server_default="draft"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("time_zone", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=240)),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="manual"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("posted_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        sa.CheckConstraint(
            (
                "transaction_type IN ("
                "'income', 'expense', 'transfer', 'fx_exchange', 'refund', 'adjustment')"
            ),
            name="ck_transaction_type",
        ),
        sa.CheckConstraint("status IN ('draft', 'posted', 'voided')", name="ck_transaction_status"),
        sa.CheckConstraint(
            "source IN ('manual', 'receipt', 'import', 'system')",
            name="ck_transaction_source",
        ),
    )
    op.create_index("ix_transactions_local_date", "transactions", ["local_date"])
    op.create_table(
        "account_movements",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "transaction_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("transactions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "currency_code",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("amount_minor <> 0", name="ck_movement_nonzero"),
    )
    op.create_index(
        "ix_movements_account_transaction",
        "account_movements",
        ["account_id", "transaction_id"],
    )
    op.create_table(
        "categories",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("categories.id")),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("category_type", sa.String(length=8), nullable=False),
        sa.Column("icon", sa.String(length=48)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.CheckConstraint("category_type IN ('income', 'expense')", name="ck_category_type"),
    )
    op.create_table(
        "category_allocations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "transaction_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("transactions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "currency_code",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=False,
        ),
        sa.CheckConstraint("direction IN ('income', 'expense')", name="ck_allocation_direction"),
        sa.CheckConstraint("amount_minor <> 0", name="ck_allocation_nonzero"),
    )
    op.create_table(
        "exchange_rates",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "base_currency",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=False,
        ),
        sa.Column(
            "quote_currency",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=False,
        ),
        sa.Column("rate", sa.Numeric(24, 12), nullable=False),
        sa.Column("rate_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("is_manual_override", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint("rate > 0", name="ck_exchange_rate_positive"),
    )
    op.create_index(
        "ix_exchange_rates_pair_date",
        "exchange_rates",
        ["base_currency", "quote_currency", "rate_date"],
    )
    op.execute(
        "INSERT INTO currencies (code, name, symbol_key, minor_units, is_active) "
        "VALUES ('BYN', 'Белорусский рубль', 'byn', 2, TRUE), "
        "('EUR', 'Евро', 'eur', 2, TRUE), "
        "('USD', 'Доллар США', 'usd', 2, TRUE), "
        "('RUB', 'Российский рубль', 'rub', 2, TRUE)"
    )


def downgrade() -> None:
    op.drop_index("ix_exchange_rates_pair_date", table_name="exchange_rates")
    op.drop_table("exchange_rates")
    op.drop_table("category_allocations")
    op.drop_table("categories")
    op.drop_index("ix_movements_account_transaction", table_name="account_movements")
    op.drop_table("account_movements")
    op.drop_index("ix_transactions_local_date", table_name="transactions")
    op.drop_table("transactions")
    op.drop_table("accounts")
    op.drop_table("currencies")
