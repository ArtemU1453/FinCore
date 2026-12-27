from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Currency(Base):
    __tablename__ = "currencies"
    __table_args__ = (
        CheckConstraint("minor_units >= 0 AND minor_units <= 6", name="ck_currency_minor_units"),
    )

    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    symbol_key: Mapped[str] = mapped_column(String(32), nullable=False)
    minor_units: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=2)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint(
            "account_type IN ('bank', 'cash', 'card', 'savings', 'other')",
            name="ck_account_type",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_type: Mapped[str] = mapped_column(String(16), nullable=False)
    currency_code: Mapped[str] = mapped_column(ForeignKey("currencies.code"), nullable=False)
    opening_balance_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    opening_date: Mapped[date] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)

    movements: Mapped[list["AccountMovement"]] = relationship(back_populates="account")


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        CheckConstraint(
            (
                "transaction_type IN ("
                "'income', 'expense', 'transfer', 'fx_exchange', 'refund', 'adjustment')"
            ),
            name="ck_transaction_type",
        ),
        CheckConstraint(
            "status IN ('draft', 'posted', 'voided')",
            name="ck_transaction_status",
        ),
        CheckConstraint(
            "source IN ('manual', 'receipt', 'import', 'system')",
            name="ck_transaction_source",
        ),
        CheckConstraint("exchange_fee_minor >= 0", name="ck_transaction_exchange_fee_nonnegative"),
        CheckConstraint(
            "transaction_type != 'fx_exchange' OR ("
            "exchange_source_amount_minor IS NOT NULL AND exchange_source_amount_minor > 0 "
            "AND exchange_target_amount_minor IS NOT NULL AND exchange_target_amount_minor > 0 "
            "AND exchange_rate IS NOT NULL AND exchange_rate > 0 "
            "AND exchange_fee_currency_code IS NOT NULL)",
            name="ck_transaction_fx_exchange_fields",
        ),
        Index("ix_transactions_local_date", "local_date"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    transaction_type: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="draft")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    local_date: Mapped[date] = mapped_column(Date, nullable=False)
    time_zone: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(240))
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    exchange_source_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    exchange_target_amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    exchange_rate: Mapped[Decimal | None] = mapped_column(Numeric(24, 12))
    exchange_fee_minor: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    exchange_fee_currency_code: Mapped[str | None] = mapped_column(ForeignKey("currencies.code"))

    movements: Mapped[list["AccountMovement"]] = relationship(back_populates="transaction")
    allocations: Mapped[list["CategoryAllocation"]] = relationship(back_populates="transaction")


class AccountMovement(Base):
    __tablename__ = "account_movements"
    __table_args__ = (
        CheckConstraint("amount_minor <> 0", name="ck_movement_nonzero"),
        Index("ix_movements_account_transaction", "account_id", "transaction_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    transaction_id: Mapped[UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="RESTRICT"), nullable=False
    )
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=False
    )
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency_code: Mapped[str] = mapped_column(ForeignKey("currencies.code"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )

    transaction: Mapped[Transaction] = relationship(back_populates="movements")
    account: Mapped[Account] = relationship(back_populates="movements")


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint("category_type IN ('income', 'expense')", name="ck_category_type"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("categories.id"))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    category_type: Mapped[str] = mapped_column(String(8), nullable=False)
    icon: Mapped[str | None] = mapped_column(String(48))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class CategoryAllocation(Base):
    __tablename__ = "category_allocations"
    __table_args__ = (
        CheckConstraint("direction IN ('income', 'expense')", name="ck_allocation_direction"),
        CheckConstraint("amount_minor <> 0", name="ck_allocation_nonzero"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    transaction_id: Mapped[UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="RESTRICT"), nullable=False
    )
    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), nullable=False
    )
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency_code: Mapped[str] = mapped_column(ForeignKey("currencies.code"), nullable=False)

    transaction: Mapped[Transaction] = relationship(back_populates="allocations")


class ExchangeRate(Base):
    __tablename__ = "exchange_rates"
    __table_args__ = (
        CheckConstraint("rate > 0", name="ck_exchange_rate_positive"),
        Index("ix_exchange_rates_pair_date", "base_currency", "quote_currency", "rate_date"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    base_currency: Mapped[str] = mapped_column(ForeignKey("currencies.code"), nullable=False)
    quote_currency: Mapped[str] = mapped_column(ForeignKey("currencies.code"), nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    rate_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    is_manual_override: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )



class Budget(Base):
    __tablename__ = "budgets"
    __table_args__ = (
        CheckConstraint(
            "period_type IN ('monthly', 'custom')",
            name="ck_budget_period_type",
        ),
        CheckConstraint("start_date <= end_date", name="ck_budget_date_range"),
        CheckConstraint(
            "total_limit_minor IS NULL OR total_limit_minor > 0",
            name="ck_budget_total_limit_positive",
        ),
        Index("ix_budgets_period", "start_date", "end_date"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    period_type: Mapped[str] = mapped_column(String(12), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(ForeignKey("currencies.code"), nullable=False)
    total_limit_minor: Mapped[int | None] = mapped_column(BigInteger)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc)
    )
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)

    limits: Mapped[list["BudgetLimit"]] = relationship(
        back_populates="budget",
        cascade="all, delete-orphan",
        order_by="BudgetLimit.id",
    )


class BudgetLimit(Base):
    __tablename__ = "budget_limits"
    __table_args__ = (
        UniqueConstraint("budget_id", "category_id", name="uq_budget_limit_category"),
        CheckConstraint("limit_minor > 0", name="ck_budget_limit_positive"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    budget_id: Mapped[UUID] = mapped_column(
        ForeignKey("budgets.id", ondelete="CASCADE"), nullable=False
    )
    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("categories.id", ondelete="RESTRICT"), nullable=False
    )
    limit_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)

    budget: Mapped["Budget"] = relationship(back_populates="limits")
