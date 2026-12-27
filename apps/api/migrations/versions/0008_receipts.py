"""Add receipt attachments and itemized review workflow.

Revision ID: 0008_receipts
Revises: 0007_budgets
Create Date: 2026-12-27
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_receipts"
down_revision = "0007_budgets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "attachments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False, unique=True),
        sa.Column("storage_key", sa.String(length=80), nullable=False, unique=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_table(
        "receipts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "attachment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("attachments.id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column("merchant_name", sa.String(length=160), nullable=True),
        sa.Column("purchased_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("local_date", sa.Date(), nullable=True),
        sa.Column("time_zone", sa.String(length=64), nullable=True),
        sa.Column(
            "currency_code",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=True,
        ),
        sa.Column("total_minor", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="uploaded"),
        sa.Column("ocr_status", sa.String(length=20), nullable=False, server_default="not_started"),
        sa.Column("ocr_provider", sa.String(length=64), nullable=True),
        sa.Column("ocr_text", sa.Text(), nullable=True),
        sa.Column("ocr_error", sa.Text(), nullable=True),
        sa.Column(
            "transaction_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("transactions.id", ondelete="RESTRICT"),
            nullable=True,
            unique=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default="1"),
        sa.CheckConstraint(
            "status IN ('uploaded', 'needs_review', 'confirmed', 'rejected')",
            name="ck_receipt_status",
        ),
        sa.CheckConstraint(
            "ocr_status IN ('not_started', 'pending', 'completed', 'failed', 'unavailable')",
            name="ck_receipt_ocr_status",
        ),
        sa.CheckConstraint(
            "total_minor IS NULL OR total_minor > 0",
            name="ck_receipt_total_positive",
        ),
    )
    op.create_index("ix_receipts_local_date", "receipts", ["local_date"])
    op.create_index("ix_receipts_status_created", "receipts", ["status", "created_at"])
    op.create_table(
        "receipt_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "receipt_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("receipts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("name", sa.String(length=240), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False, server_default="1"),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("unit_price_minor", sa.BigInteger(), nullable=True),
        sa.Column("discount_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("total_minor", sa.BigInteger(), nullable=True),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=True),
        sa.CheckConstraint("quantity > 0", name="ck_receipt_item_quantity_positive"),
        sa.CheckConstraint(
            "unit_price_minor IS NULL OR unit_price_minor >= 0",
            name="ck_receipt_item_unit_price_nonnegative",
        ),
        sa.CheckConstraint("discount_minor >= 0", name="ck_receipt_item_discount_nonnegative"),
        sa.CheckConstraint(
            "confidence IS NULL OR confidence BETWEEN 0 AND 1",
            name="ck_receipt_item_confidence_range",
        ),
        sa.CheckConstraint(
            "total_minor IS NULL OR total_minor >= 0",
            name="ck_receipt_item_total_nonnegative",
        ),
        sa.CheckConstraint("position >= 0", name="ck_receipt_item_position_nonnegative"),
    )
    op.create_index(
        "ix_receipt_items_receipt_position",
        "receipt_items",
        ["receipt_id", "position"],
    )


def downgrade() -> None:
    op.drop_index("ix_receipt_items_receipt_position", table_name="receipt_items")
    op.drop_table("receipt_items")
    op.drop_index("ix_receipts_status_created", table_name="receipts")
    op.drop_index("ix_receipts_local_date", table_name="receipts")
    op.drop_table("receipts")
    op.drop_table("attachments")
