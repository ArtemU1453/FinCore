"""Add monthly and custom period budgets.

Revision ID: 0007_budgets
Revises: 0006_fx_exchange_fields
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_budgets"
down_revision = "0006_fx_exchange_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "budgets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("period_type", sa.String(length=12), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column(
            "currency_code",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=False,
        ),
        sa.Column("total_limit_minor", sa.BigInteger(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        sa.CheckConstraint(
            "period_type IN ('monthly', 'custom')",
            name="ck_budget_period_type",
        ),
        sa.CheckConstraint("start_date <= end_date", name="ck_budget_date_range"),
        sa.CheckConstraint(
            "total_limit_minor IS NULL OR total_limit_minor > 0",
            name="ck_budget_total_limit_positive",
        ),
    )
    op.create_index("ix_budgets_period", "budgets", ["start_date", "end_date"])
    op.create_table(
        "budget_limits",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
        ),
        sa.Column(
            "budget_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("budgets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("limit_minor", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("budget_id", "category_id", name="uq_budget_limit_category"),
        sa.CheckConstraint("limit_minor > 0", name="ck_budget_limit_positive"),
    )


def downgrade() -> None:
    op.drop_table("budget_limits")
    op.drop_index("ix_budgets_period", table_name="budgets")
    op.drop_table("budgets")
