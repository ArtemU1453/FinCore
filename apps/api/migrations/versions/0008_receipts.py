"""Add private receipt attachments and reviewable receipt items.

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
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("upload_status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "upload_status IN ('pending', 'uploaded', 'failed')",
            name="ck_attachment_upload_status",
        ),
    )
    op.create_index(
        "ix_attachments_sha256_created",
        "attachments",
        ["sha256", "created_at"],
    )
    op.create_table(
        "receipts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "attachment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("attachments.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "transaction_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("transactions.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("merchant", sa.String(length=160), nullable=True),
        sa.Column("receipt_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "currency_code",
            sa.String(length=3),
            sa.ForeignKey("currencies.code"),
            nullable=False,
        ),
        sa.Column("subtotal_minor", sa.BigInteger(), nullable=True),
        sa.Column("discount_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("tax_minor", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("recognition_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('uploaded', 'review_required', 'confirmed', "
            "'posted', 'failed', 'rejected')",
            name="ck_receipt_status",
        ),
        sa.CheckConstraint("total_minor > 0", name="ck_receipt_total_positive"),
        sa.CheckConstraint(
            "discount_minor >= 0 AND tax_minor >= 0",
            name="ck_receipt_adjustments_nonnegative",
        ),
        sa.UniqueConstraint("attachment_id", name="uq_receipt_attachment"),
    )
    op.create_index("ix_receipts_status_date", "receipts", ["status", "receipt_date"])
    op.create_table(
        "receipt_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "receipt_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("receipts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=240), nullable=False),
        sa.Column("quantity", sa.Numeric(18, 6), nullable=False),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("unit_price_minor", sa.BigInteger(), nullable=False),
        sa.Column("gross_total_minor", sa.BigInteger(), nullable=False),
        sa.Column("discount_minor", sa.BigInteger(), nullable=False),
        sa.Column("final_total_minor", sa.BigInteger(), nullable=False),
        sa.Column(
            "category_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("categories.id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column("confidence", sa.Numeric(5, 4), nullable=True),
        sa.Column("review_status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("quantity > 0", name="ck_receipt_item_quantity_positive"),
        sa.CheckConstraint(
            "unit_price_minor >= 0 AND gross_total_minor >= 0 "
            "AND discount_minor >= 0 AND final_total_minor > 0",
            name="ck_receipt_item_amounts",
        ),
        sa.CheckConstraint(
            "review_status IN ('suggested', 'approved', 'corrected', 'uncertain')",
            name="ck_receipt_item_review_status",
        ),
    )
    op.create_index("ix_receipt_items_receipt", "receipt_items", ["receipt_id"])


def downgrade() -> None:
    op.drop_index("ix_receipt_items_receipt", table_name="receipt_items")
    op.drop_table("receipt_items")
    op.drop_index("ix_receipts_status_date", table_name="receipts")
    op.drop_table("receipts")
    op.drop_index("ix_attachments_sha256_created", table_name="attachments")
    op.drop_table("attachments")
