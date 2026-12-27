import re
import unicodedata
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ledger import Category, ReceiptItemCategoryRule


def normalize_receipt_label(value: str | None, *, limit: int) -> str:
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized[:limit]


def save_receipt_category_rule(
    db: Session,
    *,
    item_name: str,
    merchant_name: str | None,
    category_id: UUID,
) -> ReceiptItemCategoryRule | None:
    name_key = normalize_receipt_label(item_name, limit=240)
    if not name_key:
        return None

    merchant_key = normalize_receipt_label(merchant_name, limit=160)
    rule = db.scalar(
        select(ReceiptItemCategoryRule).where(
            ReceiptItemCategoryRule.name_key == name_key,
            ReceiptItemCategoryRule.merchant_key == merchant_key,
        )
    )
    now = datetime.now(timezone.utc)
    if rule is None:
        rule = ReceiptItemCategoryRule(
            name_key=name_key,
            merchant_key=merchant_key,
            category_id=category_id,
            confirmation_count=1,
            created_at=now,
            updated_at=now,
        )
        db.add(rule)
    elif rule.category_id == category_id:
        rule.confirmation_count += 1
        rule.updated_at = now
    else:
        rule.category_id = category_id
        rule.confirmation_count = 1
        rule.updated_at = now
    return rule


def find_receipt_category_rule(
    db: Session,
    *,
    item_name: str,
    merchant_name: str | None,
) -> ReceiptItemCategoryRule | None:
    name_key = normalize_receipt_label(item_name, limit=240)
    if not name_key:
        return None

    merchant_key = normalize_receipt_label(merchant_name, limit=160)
    merchant_keys = [merchant_key] if not merchant_key else [merchant_key, ""]
    for key in merchant_keys:
        rule = db.scalar(
            select(ReceiptItemCategoryRule)
            .join(Category, Category.id == ReceiptItemCategoryRule.category_id)
            .where(
                ReceiptItemCategoryRule.name_key == name_key,
                ReceiptItemCategoryRule.merchant_key == key,
                Category.is_active.is_(True),
                Category.category_type == "expense",
            )
        )
        if rule is not None:
            return rule
    return None
