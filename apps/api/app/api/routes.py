import hashlib
import json
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.auth import require_auth
from app.api.deps import get_db
from app.api.schemas import (
    AccountCreate,
    AccountRead,
    CategoryCreate,
    CategoryRead,
    TransactionCreate,
    TransactionRead,
)
from app.domain.ledger import build_transfer_movements
from app.models.sync import IdempotencyRecord
from app.models.ledger import (
    Account,
    AccountMovement,
    Category,
    CategoryAllocation,
    Currency,
    Transaction,
)

router = APIRouter(
    prefix="/api/v1",
    tags=["finance"],
    dependencies=[Depends(require_auth)],
)


def _account_balance(db: Session, account: Account) -> int:
    posted_total = db.scalar(
        select(func.coalesce(func.sum(AccountMovement.amount_minor), 0))
        .join(Transaction, Transaction.id == AccountMovement.transaction_id)
        .where(
            AccountMovement.account_id == account.id,
            Transaction.status == "posted",
        )
    )
    return account.opening_balance_minor + int(posted_total or 0)


@router.get("/currencies")
def list_currencies(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    currencies = db.scalars(
        select(Currency).where(Currency.is_active.is_(True)).order_by(Currency.code)
    ).all()
    return [
        {
            "code": currency.code,
            "name": currency.name,
            "symbol_key": currency.symbol_key,
            "minor_units": currency.minor_units,
        }
        for currency in currencies
    ]


@router.get("/categories", response_model=list[CategoryRead])
def list_categories(db: Session = Depends(get_db)) -> list[Category]:
    return list(
        db.scalars(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.category_type, Category.name)
        ).all()
    )


@router.post(
    "/categories",
    response_model=CategoryRead,
    status_code=status.HTTP_201_CREATED,
)
def create_category(
    payload: CategoryCreate,
    db: Session = Depends(get_db),
) -> Category:
    if payload.parent_id is not None:
        parent = db.get(Category, payload.parent_id)
        if parent is None or not parent.is_active:
            raise HTTPException(status_code=404, detail="Родительская категория не найдена.")
        if parent.category_type != payload.category_type:
            raise HTTPException(
                status_code=422,
                detail="Подкатегория должна иметь тот же тип, что и родительская.",
            )

    category = Category(
        name=payload.name,
        category_type=payload.category_type,
        parent_id=payload.parent_id,
        icon=payload.icon,
    )
    db.add(category)
    db.commit()
    db.refresh(category)
    return category


@router.get("/accounts", response_model=list[AccountRead])
def list_accounts(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    accounts = db.scalars(
        select(Account).where(Account.is_active.is_(True)).order_by(Account.name)
    ).all()
    return [
        {
            "id": account.id,
            "name": account.name,
            "account_type": account.account_type,
            "currency_code": account.currency_code,
            "opening_balance_minor": account.opening_balance_minor,
            "balance_minor": _account_balance(db, account),
            "opening_date": account.opening_date,
            "is_active": account.is_active,
            "notes": account.notes,
        }
        for account in accounts
    ]


@router.post("/accounts", response_model=AccountRead, status_code=status.HTTP_201_CREATED)
def create_account(
    payload: AccountCreate,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    currency = db.get(Currency, payload.currency_code.upper())
    if currency is None or not currency.is_active:
        raise HTTPException(status_code=422, detail="Неизвестная или отключённая валюта.")

    account = Account(
        name=payload.name.strip(),
        account_type=payload.account_type,
        currency_code=currency.code,
        opening_balance_minor=payload.opening_balance_minor,
        opening_date=payload.opening_date,
        notes=payload.notes,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return {
        "id": account.id,
        "name": account.name,
        "account_type": account.account_type,
        "currency_code": account.currency_code,
        "opening_balance_minor": account.opening_balance_minor,
        "balance_minor": account.opening_balance_minor,
        "opening_date": account.opening_date,
        "is_active": account.is_active,
        "notes": account.notes,
    }


@router.get("/transactions", response_model=list[TransactionRead])
def list_transactions(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[Transaction]:
    return list(
        db.scalars(
            select(Transaction)
            .options(selectinload(Transaction.movements))
            .order_by(Transaction.occurred_at.desc(), Transaction.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )


@router.post(
    "/transactions",
    response_model=TransactionRead,
    status_code=status.HTTP_201_CREATED,
)
def create_transaction(
    payload: TransactionCreate,
    idempotency_key: str = Header(
        alias="Idempotency-Key",
        min_length=16,
        max_length=128,
    ),
    db: Session = Depends(get_db),
) -> Transaction:
    canonical_payload = json.dumps(
        payload.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    request_hash = hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()
    existing_record = db.get(IdempotencyRecord, idempotency_key)
    if existing_record is not None:
        if existing_record.request_hash != request_hash:
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key уже использован для другой операции.",
            )
        existing_transaction = db.scalar(
            select(Transaction)
            .options(selectinload(Transaction.movements))
            .where(Transaction.id == existing_record.transaction_id)
        )
        if existing_transaction is None:
            raise HTTPException(status_code=409, detail="Запись идемпотентности повреждена.")
        return existing_transaction

    account = db.get(Account, payload.account_id)
    if account is None or not account.is_active:
        raise HTTPException(status_code=404, detail="Счёт не найден или отключён.")

    currency_code = payload.currency_code.upper()
    if account.currency_code != currency_code:
        raise HTTPException(status_code=422, detail="Валюта операции не совпадает с валютой счёта.")

    movements: list[tuple[UUID, int, str]]
    allocation: CategoryAllocation | None = None

    if payload.transaction_type == "transfer":
        if payload.category_id is not None or payload.target_account_id is None:
            raise HTTPException(
                status_code=422,
                detail="Для перевода укажите счёт-получатель и не указывайте категорию.",
            )
        target = db.get(Account, payload.target_account_id)
        if target is None or not target.is_active:
            raise HTTPException(status_code=404, detail="Счёт-получатель не найден.")
        try:
            transfer = build_transfer_movements(
                account.id,
                target.id,
                payload.amount_minor,
                currency_code,
                account.currency_code,
                target.currency_code,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        movements = [
            (item.account_id, item.amount_minor, item.currency_code)
            for item in transfer
        ]
    else:
        if payload.target_account_id is not None:
            raise HTTPException(
                status_code=422,
                detail="Счёт-получатель допустим только для перевода.",
            )
        if payload.category_id is None:
            raise HTTPException(status_code=422, detail="Для дохода или расхода нужна категория.")
        category = db.get(Category, payload.category_id)
        if category is None or not category.is_active:
            raise HTTPException(status_code=404, detail="Категория не найдена или отключена.")
        if category.category_type != payload.transaction_type:
            raise HTTPException(
                status_code=422,
                detail="Тип категории не соответствует типу операции.",
            )
        signed_amount = (
            payload.amount_minor
            if payload.transaction_type == "income"
            else -payload.amount_minor
        )
        movements = [(account.id, signed_amount, currency_code)]
        allocation = CategoryAllocation(
            category_id=category.id,
            direction=payload.transaction_type,
            amount_minor=payload.amount_minor,
            currency_code=currency_code,
        )

    transaction = Transaction(
        transaction_type=payload.transaction_type,
        status="posted",
        occurred_at=payload.occurred_at,
        local_date=payload.local_date,
        time_zone=payload.time_zone,
        description=payload.description,
        source="manual",
        posted_at=datetime.now(timezone.utc),
    )
    transaction.movements = [
        AccountMovement(
            account_id=account_id,
            amount_minor=amount,
            currency_code=movement_currency,
        )
        for account_id, amount, movement_currency in movements
    ]
    if allocation is not None:
        transaction.allocations = [allocation]

    db.add(transaction)
    db.flush()
    db.add(
        IdempotencyRecord(
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            transaction_id=transaction.id,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        concurrent_record = db.get(IdempotencyRecord, idempotency_key)
        if concurrent_record is None:
            raise
        if concurrent_record.request_hash != request_hash:
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key уже использован для другой операции.",
            )
        concurrent_transaction = db.scalar(
            select(Transaction)
            .options(selectinload(Transaction.movements))
            .where(Transaction.id == concurrent_record.transaction_id)
        )
        if concurrent_transaction is None:
            raise HTTPException(status_code=409, detail="Запись идемпотентности повреждена.")
        return concurrent_transaction

    db.refresh(transaction)
    return db.scalar(
        select(Transaction)
        .options(selectinload(Transaction.movements))
        .where(Transaction.id == transaction.id)
    )
