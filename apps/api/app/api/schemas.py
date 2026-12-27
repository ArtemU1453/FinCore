import calendar
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    account_type: Literal["bank", "cash", "card", "savings", "other"]
    currency_code: str = Field(min_length=3, max_length=3)
    opening_balance_minor: int = 0
    opening_date: date
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must contain non-whitespace characters")
        return normalized

    @field_validator("currency_code")
    @classmethod
    def normalize_currency_code(cls, value: str) -> str:
        return value.upper()


class AccountRead(BaseModel):
    id: UUID
    name: str
    account_type: str
    currency_code: str
    opening_balance_minor: int
    balance_minor: int
    balance_byn_minor: int | None = None
    balance_byn_rate_date: date | None = None
    balance_byn_is_manual_override: bool | None = None
    opening_date: date
    is_active: bool
    notes: str | None


class TransactionCreate(BaseModel):
    transaction_type: Literal["income", "expense", "transfer"]
    account_id: UUID
    target_account_id: UUID | None = None
    amount_minor: int = Field(gt=0)
    currency_code: str = Field(min_length=3, max_length=3)
    category_id: UUID | None = None
    occurred_at: datetime
    local_date: date
    time_zone: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=240)

    @field_validator("currency_code")
    @classmethod
    def normalize_currency_code(cls, value: str) -> str:
        return value.upper()

    @field_validator("time_zone")
    @classmethod
    def validate_time_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("time_zone must be a valid IANA timezone") from exc
        return value

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset")
        return value

    @model_validator(mode="after")
    def local_date_must_match_timezone(self) -> "TransactionCreate":
        local_occurred_date = self.occurred_at.astimezone(ZoneInfo(self.time_zone)).date()
        if local_occurred_date != self.local_date:
            raise ValueError("local_date must match occurred_at in the supplied time_zone")
        return self


class ExchangeCreate(BaseModel):
    source_account_id: UUID
    target_account_id: UUID
    source_amount_minor: int = Field(gt=0)
    target_amount_minor: int = Field(gt=0)
    fee_amount_minor: int = Field(default=0, ge=0)
    fee_category_id: UUID | None = None
    occurred_at: datetime
    local_date: date
    time_zone: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=240)

    @field_validator("time_zone")
    @classmethod
    def validate_time_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("time_zone must be a valid IANA timezone") from exc
        return value

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset")
        return value

    @model_validator(mode="after")
    def validate_exchange_fields(self) -> "ExchangeCreate":
        if self.source_account_id == self.target_account_id:
            raise ValueError("source and target accounts must be different")
        local_occurred_date = self.occurred_at.astimezone(ZoneInfo(self.time_zone)).date()
        if local_occurred_date != self.local_date:
            raise ValueError("local_date must match occurred_at in the supplied time_zone")
        if self.fee_amount_minor == 0 and self.fee_category_id is not None:
            raise ValueError("fee_category_id is only valid when a fee is charged")
        if self.fee_amount_minor > 0 and self.fee_category_id is None:
            raise ValueError("fee_category_id is required when a fee is charged")
        return self


class MovementRead(BaseModel):
    account_id: UUID
    amount_minor: int
    currency_code: str


class TransactionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    transaction_type: str
    status: str
    occurred_at: datetime
    local_date: date
    time_zone: str
    description: str | None
    movements: list[MovementRead]
    exchange_source_amount_minor: int | None = None
    exchange_target_amount_minor: int | None = None
    exchange_rate: Decimal | None = None
    exchange_fee_minor: int = 0
    exchange_fee_currency_code: str | None = None



class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    category_type: Literal["income", "expense"]
    parent_id: UUID | None = None
    icon: str | None = Field(default=None, max_length=48)

    @field_validator("name")
    @classmethod
    def normalize_category_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must contain non-whitespace characters")
        return normalized


class CategoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    parent_id: UUID | None
    name: str
    category_type: str
    icon: str | None
    is_active: bool


class ExchangeRateOverrideCreate(BaseModel):
    base_currency: str = Field(min_length=3, max_length=3)
    rate: Decimal = Field(gt=0, max_digits=24, decimal_places=12)
    rate_date: date
    note: str | None = Field(default=None, max_length=500)

    @field_validator("base_currency")
    @classmethod
    def normalize_base_currency(cls, value: str) -> str:
        return value.upper()


class ExchangeRateRead(BaseModel):
    id: UUID
    base_currency: str
    quote_currency: str
    rate: str
    rate_date: datetime
    source: str
    is_manual_override: bool
    note: str | None
    created_at: datetime


class ExchangeRateSyncResult(BaseModel):
    provider: str
    received: int
    inserted: int
    updated: int
    skipped: int
    latest_rate_date: date | None



class AttachmentRead(BaseModel):
    id: UUID
    file_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    upload_status: str
    duplicate_of: UUID | None = None
    created_at: datetime


class ReceiptCreate(BaseModel):
    attachment_id: UUID
    merchant: str | None = Field(default=None, max_length=160)
    receipt_date: datetime | None = None
    currency_code: str = Field(min_length=3, max_length=3)
    subtotal_minor: int | None = Field(default=None, ge=0)
    discount_minor: int = Field(default=0, ge=0)
    tax_minor: int = Field(default=0, ge=0)
    total_minor: int = Field(gt=0)

    @field_validator("currency_code")
    @classmethod
    def normalize_receipt_currency(cls, value: str) -> str:
        return value.upper()

    @field_validator("receipt_date")
    @classmethod
    def receipt_datetime_must_be_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("receipt_date must include a timezone offset")
        return value

    @field_validator("merchant")
    @classmethod
    def normalize_merchant(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None


class ReceiptItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=240)
    quantity: Decimal = Field(default=Decimal("1"), gt=0, max_digits=18, decimal_places=6)
    unit: str | None = Field(default=None, max_length=32)
    unit_price_minor: int = Field(default=0, ge=0)
    gross_total_minor: int = Field(ge=0)
    discount_minor: int = Field(default=0, ge=0)
    final_total_minor: int = Field(gt=0)
    category_id: UUID | None = None
    review_status: Literal["suggested", "approved", "corrected", "uncertain"] = "corrected"

    @field_validator("name")
    @classmethod
    def normalize_item_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must contain non-whitespace characters")
        return normalized


class ReceiptItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=240)
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=6)
    unit: str | None = Field(default=None, max_length=32)
    unit_price_minor: int | None = Field(default=None, ge=0)
    gross_total_minor: int | None = Field(default=None, ge=0)
    discount_minor: int | None = Field(default=None, ge=0)
    final_total_minor: int | None = Field(default=None, gt=0)
    category_id: UUID | None = None
    review_status: Literal["suggested", "approved", "corrected", "uncertain"] | None = None


class ReceiptItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    quantity: Decimal
    unit: str | None
    unit_price_minor: int
    gross_total_minor: int
    discount_minor: int
    final_total_minor: int
    category_id: UUID | None
    confidence: Decimal | None
    review_status: str


class ReceiptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    attachment_id: UUID
    transaction_id: UUID | None
    merchant: str | None
    receipt_date: datetime | None
    currency_code: str
    subtotal_minor: int | None
    discount_minor: int
    tax_minor: int
    total_minor: int
    status: str
    created_at: datetime
    updated_at: datetime
    items: list[ReceiptItemRead]


class ReceiptConfirm(BaseModel):
    account_id: UUID
    occurred_at: datetime
    local_date: date
    time_zone: str = Field(min_length=1, max_length=64)

    @field_validator("time_zone")
    @classmethod
    def validate_receipt_time_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("time_zone must be a valid IANA timezone") from exc
        return value

    @field_validator("occurred_at")
    @classmethod
    def receipt_datetime_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset")
        return value

    @model_validator(mode="after")
    def local_date_must_match_timezone(self) -> "ReceiptConfirm":
        if self.occurred_at.astimezone(ZoneInfo(self.time_zone)).date() != self.local_date:
            raise ValueError("local_date must match occurred_at in the supplied time_zone")
        return self

class BudgetLimitCreate(BaseModel):
    category_id: UUID
    limit_minor: int = Field(gt=0)


class BudgetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    period_type: Literal["monthly", "custom"]
    start_date: date
    end_date: date
    currency_code: str = Field(min_length=3, max_length=3)
    total_limit_minor: int | None = Field(default=None, gt=0)
    limits: list[BudgetLimitCreate] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def normalize_budget_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("name must contain non-whitespace characters")
        return normalized

    @field_validator("currency_code")
    @classmethod
    def normalize_budget_currency(cls, value: str) -> str:
        return value.upper()

    @model_validator(mode="after")
    def validate_budget_period_and_limits(self) -> "BudgetCreate":
        if self.end_date < self.start_date:
            raise ValueError("end_date must not be before start_date")
        if self.period_type == "monthly":
            last_day = calendar.monthrange(self.start_date.year, self.start_date.month)[1]
            if (
                self.start_date.day != 1
                or self.end_date.year != self.start_date.year
                or self.end_date.month != self.start_date.month
                or self.end_date.day != last_day
            ):
                raise ValueError("monthly budget must cover one complete calendar month")
        category_ids = [item.category_id for item in self.limits]
        if len(category_ids) != len(set(category_ids)):
            raise ValueError("budget category limits must be unique")
        if self.total_limit_minor is None and not self.limits:
            raise ValueError("provide a total limit or at least one category limit")
        if (
            self.total_limit_minor is not None
            and sum(item.limit_minor for item in self.limits) > self.total_limit_minor
        ):
            raise ValueError("sum of category limits cannot exceed the total budget limit")
        return self


class BudgetLineRead(BaseModel):
    category_id: UUID
    category_name: str
    limit_minor: int
    spent_minor: int
    remaining_minor: int
    usage_percent: str


class BudgetRead(BaseModel):
    id: UUID
    name: str
    period_type: str
    start_date: date
    end_date: date
    currency_code: str
    total_limit_minor: int | None
    total_spent_minor: int
    total_remaining_minor: int | None
    usage_percent: str | None
    unconverted_allocations: int
    is_complete: bool
    is_active: bool
    limits: list[BudgetLineRead]


class AnalyticsPeriodRead(BaseModel):
    period: str
    income_minor: int
    expense_minor: int
    net_minor: int


class AnalyticsCategoryRead(BaseModel):
    category_id: UUID
    category_name: str
    amount_minor: int
    share_percent: str


class AnalyticsRead(BaseModel):
    from_date: date
    to_date: date
    currency_code: str
    income_minor: int
    expense_minor: int
    net_minor: int
    savings_rate_percent: str | None
    unconverted_allocations: int
    is_complete: bool
    monthly: list[AnalyticsPeriodRead]
    expense_categories: list[AnalyticsCategoryRead]
    income_categories: list[AnalyticsCategoryRead]
