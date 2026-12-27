"""Track manual exchange rate override metadata.

Revision ID: 0005_exchange_rate_metadata
Revises: 0004_idempotency
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_exchange_rate_metadata"
down_revision = "0004_idempotency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "exchange_rates",
        sa.Column("note", sa.Text(), nullable=True),
    )
    op.add_column(
        "exchange_rates",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


def downgrade() -> None:
    op.drop_column("exchange_rates", "created_at")
    op.drop_column("exchange_rates", "note")
