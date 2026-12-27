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
