from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Uuid, event, inspect
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.db.base import Base


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"

    idempotency_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    transaction_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("transactions.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class SyncClient(Base):
    __tablename__ = "sync_clients"

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_name: Mapped[str | None] = mapped_column(String(120))
    last_cursor: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


class SyncChange(Base):
    __tablename__ = "sync_changes"

    cursor: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    operation: Mapped[str] = mapped_column(String(12), nullable=False)
    version: Mapped[int | None] = mapped_column(Integer)
    payload: Mapped[dict | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )


_SYNC_TABLES = {
    "accounts", "transactions", "account_movements", "categories",
    "category_allocations", "exchange_rates", "budgets", "budget_limits",
    "receipts", "receipt_items", "receipt_item_category_rules",
}


def _json_value(value: object) -> object:
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "isoformat") and not isinstance(value, str):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return str(value)


@event.listens_for(Session, "before_flush")
def record_sync_changes(session: Session, _flush_context: object, _instances: object) -> None:
    pending: list[SyncChange] = []
    objects = list(session.new) + list(session.dirty) + list(session.deleted)
    seen: set[int] = set()

    for item in objects:
        if id(item) in seen:
            continue
        seen.add(id(item))
        mapper = inspect(item, raiseerr=False)
        if mapper is None or mapper.mapper.local_table.name not in _SYNC_TABLES:
            continue
        if item in session.deleted:
            operation = "delete"
        elif item in session.new:
            operation = "upsert"
            if hasattr(item, "id") and item.id is None:
                item.id = uuid4()
            if hasattr(item, "version") and item.version is None:
                item.version = 1
        elif session.is_modified(item, include_collections=False):
            operation = "upsert"
            if hasattr(item, "version") and not mapper.attrs.version.history.has_changes():
                item.version = int(item.version or 0) + 1
        else:
            continue

        values = {
            attribute.key: _json_value(getattr(item, attribute.key))
            for attribute in mapper.mapper.column_attrs
        }
        entity_id = values.get("id")
        if entity_id is None:
            continue
        pending.append(
            SyncChange(
                entity_type=mapper.mapper.local_table.name,
                entity_id=str(entity_id),
                operation=operation,
                version=values.get("version"),
                payload=None if operation == "delete" else values,
            )
        )

    session.add_all(pending)
