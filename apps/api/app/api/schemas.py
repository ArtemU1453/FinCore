from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    account_type: Literal["bank", "cash", "card", "savings", "other"]
    currency_code: str = Field(min_length=3, max_length=3)
    opening_balance_minor: int = 0
    opening_date: date
    notes: str | None = Field(default=None, max_length=4000)


class AccountRead(BaseModel):
    id: UUID
    name: str
    account_type: str
    currency_code: str
    opening_balance_minor: int
    balance_minor: int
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

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone offset")
        return value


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
