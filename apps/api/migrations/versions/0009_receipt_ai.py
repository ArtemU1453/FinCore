"""Store OpenAI receipt analysis metadata.

Revision ID: 0009_receipt_ai
Revises: 0008_receipts
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_receipt_ai"
down_revision = "0008_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("receipts", sa.Column("ai_model", sa.String(length=80), nullable=True))
    op.add_column("receipts", sa.Column("analyzed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "receipts",
        sa.Column("analysis_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "receipts",
        sa.Column("recognition_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("receipts", "recognition_data")
    op.drop_column("receipts", "analysis_started_at")
    op.drop_column("receipts", "analyzed_at")
    op.drop_column("receipts", "ai_model")
