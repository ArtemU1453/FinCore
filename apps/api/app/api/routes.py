import csv
import hashlib
import io
import json
import os
import tempfile
import zipfile
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.auth import require_auth
from app.api.deps import get_db
from app.api.schemas import (
    AccountCreate,
    AccountRead,
    AnalyticsRead,
    BudgetCreate,
    BudgetRead,
    CategoryCreate,
    CategoryRead,
    ExchangeCreate,
    ExchangeRateOverrideCreate,
    ExchangeRateRead,
    ExchangeRateSyncResult,
    ReceiptConfirmCreate,
    ReceiptItemCreate,
    ReceiptItemUpdate,
    ReceiptRead,
    ReceiptUpdate,
    SyncAckCreate,
    SyncRegisterCreate,
    TransactionCreate,
    TransactionRead,
)
from app.domain.ledger import build_transfer_movements
from app.models.ledger import (
    Account,
    AccountMovement,
    Attachment,
    Budget,
    BudgetLimit,
    Category,
    CategoryAllocation,
    Currency,
    ExchangeRate,
    Receipt,
    ReceiptItem,
    Transaction,
)
from app.models.sync import IdempotencyRecord, SyncChange, SyncClient
from app.services.exchange_rates import (
    NBRBRateProviderError,
    get_effective_rate,
    sync_nbrb_rates,
)
from app.services.receipt_ai import (
    ReceiptAIError,
    ReceiptAIUnavailable,
    analyze_receipt,
)
from app.services.receipt_learning import (
    find_receipt_category_rule,
    save_receipt_category_rule,
)
from app.services.receipt_storage import (
    MAX_RECEIPT_UPLOAD_BYTES,
    delete_receipt_file,
    detect_receipt_content_type,
    normalize_original_filename,
    read_receipt_file,
    store_receipt_file,
)

router = APIRouter(
    prefix="/api/v1",
    tags=["finance"],
    dependencies=[Depends(require_auth)],
)


@router.post("/sync/register")
def register_sync_client(
    payload: SyncRegisterCreate,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    client = db.get(SyncClient, payload.device_id)
    if client is None:
        client = SyncClient(
            device_id=payload.device_id,
            device_name=payload.device_name,
            last_cursor=0,
            created_at=now,
            last_seen_at=now,
        )
        db.add(client)
    else:
        client.device_name = payload.device_name or client.device_name
        client.last_seen_at = now
    db.commit()
    server_cursor = int(db.scalar(select(func.coalesce(func.max(SyncChange.cursor), 0))) or 0)
    return {
        "device_id": client.device_id,
        "last_cursor": client.last_cursor,
        "server_cursor": server_cursor,
    }


@router.get("/sync/pull")
def pull_sync_changes(
    device_id: str = Query(min_length=8, max_length=64),
    cursor: int = Query(default=0, ge=0),
    limit: int = Query(default=250, ge=1, le=500),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    client = db.get(SyncClient, device_id)
    if client is None:
        raise HTTPException(
            status_code=404,
            detail="Устройство не зарегистрировано для синхронизации.",
        )
    now = datetime.now(timezone.utc)
    client.last_seen_at = now
    rows = db.scalars(
        select(SyncChange)
        .where(SyncChange.cursor > cursor)
        .order_by(SyncChange.cursor)
        .limit(limit + 1)
    ).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    server_cursor = int(db.scalar(select(func.coalesce(func.max(SyncChange.cursor), 0))) or 0)
    next_cursor = page[-1].cursor if page else cursor
    db.commit()
    return {
        "device_id": device_id,
        "changes": [
            {
                "cursor": item.cursor,
                "entity_type": item.entity_type,
                "entity_id": item.entity_id,
                "operation": item.operation,
                "version": item.version,
                "payload": item.payload,
                "created_at": item.created_at,
            }
            for item in page
        ],
        "next_cursor": next_cursor,
        "server_cursor": server_cursor,
        "has_more": has_more,
    }


@router.post("/sync/ack")
def acknowledge_sync_cursor(
    payload: SyncAckCreate,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    client = db.get(SyncClient, payload.device_id)
    if client is None:
        raise HTTPException(
            status_code=404,
            detail="Устройство не зарегистрировано для синхронизации.",
        )
    server_cursor = int(db.scalar(select(func.coalesce(func.max(SyncChange.cursor), 0))) or 0)
    if payload.cursor > server_cursor:
        raise HTTPException(
            status_code=409,
            detail="Курсор синхронизации находится впереди сервера.",
        )
    if payload.cursor < client.last_cursor:
        raise HTTPException(
            status_code=409,
            detail="Нельзя уменьшить подтверждённый курсор синхронизации.",
        )
    client.last_cursor = payload.cursor
    client.last_seen_at = datetime.now(timezone.utc)
    db.commit()
    return {"device_id": client.device_id, "last_cursor": client.last_cursor}


def _account_reporting_values(
    db: Session,
    account: Account,
    balance_minor: int,
    as_of: date,
) -> tuple[int | None, date | None, bool | None]:
    if account.currency_code == "BYN":
        return balance_minor, as_of, False

    currency = db.get(Currency, account.currency_code)
    reporting_currency = db.get(Currency, "BYN")
    if currency is None or reporting_currency is None:
        return None, None, None

    end_exclusive = datetime.combine(
        as_of + timedelta(days=1),
        time.min,
        tzinfo=timezone.utc,
    )
    rate = db.scalar(
        select(ExchangeRate)
        .where(
            ExchangeRate.base_currency == account.currency_code,
            ExchangeRate.quote_currency == "BYN",
            ExchangeRate.rate_date < end_exclusive,
        )
        .order_by(
            ExchangeRate.rate_date.desc(),
            ExchangeRate.is_manual_override.desc(),
            ExchangeRate.created_at.desc(),
        )
        .limit(1)
    )
    if rate is None:
        return None, None, None

    source_major = Decimal(balance_minor) / (Decimal(10) ** currency.minor_units)
    target_minor = (
        source_major
        * rate.rate
        * (Decimal(10) ** reporting_currency.minor_units)
    ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(target_minor), rate.rate_date.date(), rate.is_manual_override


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


def _exchange_rate_payload(item: ExchangeRate) -> dict[str, object]:
    return {
        "id": item.id,
        "base_currency": item.base_currency,
        "quote_currency": item.quote_currency,
        "rate": format(item.rate, "f"),
        "rate_date": item.rate_date,
        "source": item.source,
        "is_manual_override": item.is_manual_override,
        "note": item.note,
        "created_at": item.created_at,
    }


@router.get("/exchange-rates", response_model=list[ExchangeRateRead])
def list_exchange_rates(
    as_of: date | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[dict[str, object]]:
    effective_date = as_of or datetime.now(ZoneInfo("Europe/Minsk")).date()
    end_exclusive = datetime.combine(
        effective_date + timedelta(days=1),
        time.min,
        tzinfo=timezone.utc,
    )
    items = db.scalars(
        select(ExchangeRate)
        .where(
            ExchangeRate.quote_currency == "BYN",
            ExchangeRate.rate_date < end_exclusive,
        )
        .order_by(
            ExchangeRate.base_currency,
            ExchangeRate.rate_date.desc(),
            ExchangeRate.is_manual_override.desc(),
            ExchangeRate.created_at.desc(),
        )
    ).all()

    latest_by_currency: dict[str, ExchangeRate] = {}
    for item in items:
        latest_by_currency.setdefault(item.base_currency, item)
    return [
        _exchange_rate_payload(item)
        for _, item in sorted(latest_by_currency.items())
    ]


@router.post(
    "/exchange-rates/sync",
    response_model=ExchangeRateSyncResult,
)
def sync_exchange_rates(db: Session = Depends(get_db)) -> dict[str, object]:
    try:
        summary = sync_nbrb_rates(db)
    except NBRBRateProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "provider": "NBRB",
        "received": summary.received,
        "inserted": summary.inserted,
        "updated": summary.updated,
        "skipped": summary.skipped,
        "latest_rate_date": summary.latest_rate_date,
    }


@router.post(
    "/exchange-rates/overrides",
    response_model=ExchangeRateRead,
    status_code=status.HTTP_201_CREATED,
)
def create_exchange_rate_override(
    payload: ExchangeRateOverrideCreate,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    if payload.base_currency == "BYN":
        raise HTTPException(
            status_code=422,
            detail="Для базовой валюты BYN ручной курс не требуется.",
        )
    currency = db.get(Currency, payload.base_currency)
    if currency is None or not currency.is_active:
        raise HTTPException(status_code=422, detail="Неизвестная или отключённая валюта.")

    item = ExchangeRate(
        base_currency=payload.base_currency,
        quote_currency="BYN",
        rate=payload.rate,
        rate_date=datetime.combine(payload.rate_date, time.min, tzinfo=timezone.utc),
        source="manual",
        is_manual_override=True,
        note=payload.note.strip() or None if payload.note else None,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return _exchange_rate_payload(item)






def _analytics_category_rows(
    db: Session,
    totals: dict[UUID, int],
    direction_total: int,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for category_id, amount_minor in totals.items():
        category = db.get(Category, category_id)
        rows.append(
            {
                "category_id": category_id,
                "category_name": category.name if category is not None else "Категория удалена",
                "amount_minor": amount_minor,
                "share_percent": _budget_usage_percent(amount_minor, direction_total),
            }
        )
    return sorted(rows, key=lambda item: int(item["amount_minor"]), reverse=True)


@router.get("/analytics", response_model=AnalyticsRead)
def get_analytics(
    from_date: date | None = Query(default=None, alias="from"),
    to_date: date | None = Query(default=None, alias="to"),
    currency_code: str = Query(default="BYN", min_length=3, max_length=3),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    today = datetime.now(ZoneInfo("Europe/Minsk")).date()
    effective_from = from_date or date(today.year, 1, 1)
    effective_to = to_date or today
    if effective_from > effective_to:
        raise HTTPException(
            status_code=422,
            detail="Начало периода не может быть позже его окончания.",
        )

    target_code = currency_code.upper()
    target_currency = db.get(Currency, target_code)
    if target_currency is None or not target_currency.is_active:
        raise HTTPException(status_code=422, detail="Валюта отчёта неизвестна или отключена.")

    monthly_totals: dict[str, dict[str, int]] = defaultdict(
        lambda: {"income_minor": 0, "expense_minor": 0}
    )
    category_totals: dict[str, dict[UUID, int]] = {
        "income": defaultdict(int),
        "expense": defaultdict(int),
    }
    direction_totals = {"income": 0, "expense": 0}
    unconverted_allocations = 0

    rows = db.execute(
        select(CategoryAllocation, Transaction)
        .join(Transaction, Transaction.id == CategoryAllocation.transaction_id)
        .where(
            CategoryAllocation.direction.in_(("income", "expense")),
            Transaction.status == "posted",
            Transaction.local_date >= effective_from,
            Transaction.local_date <= effective_to,
        )
        .order_by(Transaction.local_date, Transaction.created_at, Transaction.id)
    ).all()

    for allocation, transaction in rows:
        source_currency = db.get(Currency, allocation.currency_code)
        if source_currency is None:
            unconverted_allocations += 1
            continue
        rate = get_effective_rate(
            db,
            allocation.currency_code,
            target_code,
            transaction.local_date,
        )
        if rate is None:
            unconverted_allocations += 1
            continue
        source_major = Decimal(allocation.amount_minor) / (
            Decimal(10) ** source_currency.minor_units
        )
        converted_minor = (
            source_major
            * rate
            * (Decimal(10) ** target_currency.minor_units)
        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        amount = int(converted_minor)
        direction = allocation.direction
        direction_totals[direction] += amount
        category_totals[direction][allocation.category_id] += amount
        period_key = transaction.local_date.strftime("%Y-%m")
        monthly_totals[period_key][f"{direction}_minor"] += amount

    monthly: list[dict[str, object]] = []
    cursor = date(effective_from.year, effective_from.month, 1)
    last_month = date(effective_to.year, effective_to.month, 1)
    while cursor <= last_month:
        period_key = cursor.strftime("%Y-%m")
        month = monthly_totals[period_key]
        monthly.append(
            {
                "period": period_key,
                "income_minor": month["income_minor"],
                "expense_minor": month["expense_minor"],
                "net_minor": month["income_minor"] - month["expense_minor"],
            }
        )
        cursor = (
            date(cursor.year + 1, 1, 1)
            if cursor.month == 12
            else date(cursor.year, cursor.month + 1, 1)
        )

    income_minor = direction_totals["income"]
    expense_minor = direction_totals["expense"]
    net_minor = income_minor - expense_minor
    savings_rate = (
        str(
            (Decimal(net_minor) * Decimal("100") / Decimal(income_minor)).quantize(
                Decimal("0.01"),
                rounding=ROUND_HALF_UP,
            )
        )
        if income_minor > 0
        else None
    )
    return {
        "from_date": effective_from,
        "to_date": effective_to,
        "currency_code": target_code,
        "income_minor": income_minor,
        "expense_minor": expense_minor,
        "net_minor": net_minor,
        "savings_rate_percent": savings_rate,
        "unconverted_allocations": unconverted_allocations,
        "is_complete": unconverted_allocations == 0,
        "monthly": monthly,
        "expense_categories": _analytics_category_rows(
            db, category_totals["expense"], expense_minor
        ),
        "income_categories": _analytics_category_rows(
            db, category_totals["income"], income_minor
        ),
    }


def _budget_usage_percent(spent_minor: int, limit_minor: int) -> str:
    if limit_minor <= 0:
        return "0.00"
    return str(
        (Decimal(spent_minor) * Decimal("100") / Decimal(limit_minor)).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
    )


def _budget_report(db: Session, budget: Budget) -> dict[str, object]:
    budget_currency = db.get(Currency, budget.currency_code)
    if budget_currency is None:
        raise HTTPException(status_code=409, detail="Валюта бюджета больше не доступна.")

    category_limits = {item.category_id: item for item in budget.limits}
    spent_by_category: dict[UUID, int] = defaultdict(int)
    total_spent_minor = 0
    unconverted_allocations = 0

    expense_rows = db.execute(
        select(CategoryAllocation, Transaction)
        .join(Transaction, Transaction.id == CategoryAllocation.transaction_id)
        .where(
            CategoryAllocation.direction == "expense",
            Transaction.status == "posted",
            Transaction.local_date >= budget.start_date,
            Transaction.local_date <= budget.end_date,
        )
        .order_by(Transaction.local_date, Transaction.created_at, Transaction.id)
    ).all()

    for allocation, transaction in expense_rows:
        if (
            budget.total_limit_minor is None
            and category_limits
            and allocation.category_id not in category_limits
        ):
            continue
        source_currency = db.get(Currency, allocation.currency_code)
        if source_currency is None:
            unconverted_allocations += 1
            continue
        rate = get_effective_rate(
            db,
            allocation.currency_code,
            budget.currency_code,
            transaction.local_date,
        )
        if rate is None:
            unconverted_allocations += 1
            continue
        source_major = Decimal(allocation.amount_minor) / (
            Decimal(10) ** source_currency.minor_units
        )
        converted_minor = (
            source_major
            * rate
            * (Decimal(10) ** budget_currency.minor_units)
        ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        converted_value = int(converted_minor)
        total_spent_minor += converted_value
        spent_by_category[allocation.category_id] += converted_value

    limit_lines: list[dict[str, object]] = []
    for category_id, limit in category_limits.items():
        category = db.get(Category, category_id)
        category_name = category.name if category is not None else "Категория удалена"
        spent = spent_by_category.get(category_id, 0)
        limit_lines.append(
            {
                "category_id": category_id,
                "category_name": category_name,
                "limit_minor": limit.limit_minor,
                "spent_minor": spent,
                "remaining_minor": limit.limit_minor - spent,
                "usage_percent": _budget_usage_percent(spent, limit.limit_minor),
            }
        )
    limit_lines.sort(key=lambda item: str(item["category_name"]).casefold())

    total_remaining = (
        budget.total_limit_minor - total_spent_minor
        if budget.total_limit_minor is not None
        else None
    )
    return {
        "id": budget.id,
        "version": budget.version,
        "name": budget.name,
        "period_type": budget.period_type,
        "start_date": budget.start_date,
        "end_date": budget.end_date,
        "currency_code": budget.currency_code,
        "total_limit_minor": budget.total_limit_minor,
        "total_spent_minor": total_spent_minor,
        "total_remaining_minor": total_remaining,
        "usage_percent": (
            _budget_usage_percent(total_spent_minor, budget.total_limit_minor)
            if budget.total_limit_minor is not None
            else None
        ),
        "unconverted_allocations": unconverted_allocations,
        "is_complete": unconverted_allocations == 0,
        "is_active": budget.is_active,
        "limits": limit_lines,
    }


@router.get("/budgets", response_model=list[BudgetRead])
def list_budgets(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    budgets = db.scalars(
        select(Budget)
        .options(selectinload(Budget.limits))
        .where(Budget.is_active.is_(True))
        .order_by(Budget.start_date.desc(), Budget.created_at.desc())
    ).all()
    return [_budget_report(db, budget) for budget in budgets]


@router.post(
    "/budgets",
    response_model=BudgetRead,
    status_code=status.HTTP_201_CREATED,
)
def create_budget(
    payload: BudgetCreate,
    db: Session = Depends(get_db),
) -> dict[str, object]:
    currency = db.get(Currency, payload.currency_code)
    if currency is None or not currency.is_active:
        raise HTTPException(status_code=422, detail="Валюта бюджета неизвестна или отключена.")

    for item in payload.limits:
        category = db.get(Category, item.category_id)
        if category is None or not category.is_active:
            raise HTTPException(
                status_code=422,
                detail="Одна из категорий бюджета не найдена или отключена.",
            )
        if category.category_type != "expense":
            raise HTTPException(
                status_code=422,
                detail="Бюджет можно назначать только на категории расходов.",
            )
    budget = Budget(
        name=payload.name,
        period_type=payload.period_type,
        start_date=payload.start_date,
        end_date=payload.end_date,
        currency_code=payload.currency_code,
        total_limit_minor=payload.total_limit_minor,
        is_active=True,
    )
    budget.limits = [
        BudgetLimit(category_id=item.category_id, limit_minor=item.limit_minor)
        for item in payload.limits
    ]
    db.add(budget)
    db.commit()
    budget = db.scalar(
        select(Budget)
        .options(selectinload(Budget.limits))
        .where(Budget.id == budget.id)
    )
    return _budget_report(db, budget)


@router.get("/budgets/{budget_id}", response_model=BudgetRead)
def get_budget(budget_id: UUID, db: Session = Depends(get_db)) -> dict[str, object]:
    budget = db.scalar(
        select(Budget)
        .options(selectinload(Budget.limits))
        .where(Budget.id == budget_id)
    )
    if budget is None:
        raise HTTPException(status_code=404, detail="Бюджет не найден.")
    return _budget_report(db, budget)


@router.delete("/budgets/{budget_id}", status_code=status.HTTP_204_NO_CONTENT)
def archive_budget(
    budget_id: UUID,
    expected_version: int = Header(alias="If-Match", ge=1),
    db: Session = Depends(get_db),
) -> Response:
    budget = db.scalar(select(Budget).where(Budget.id == budget_id).with_for_update())
    if budget is None:
        raise HTTPException(status_code=404, detail="Бюджет не найден.")
    if budget.version != expected_version:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Бюджет изменён на другом устройстве (текущая версия {budget.version}, "
                f"ваша версия {expected_version}). Обновите список и повторите действие."
            ),
        )
    if not budget.is_active:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    budget.is_active = False
    budget.version += 1
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
    as_of = datetime.now(ZoneInfo("Europe/Minsk")).date()
    result = []
    for account in accounts:
        balance_minor = _account_balance(db, account)
        balance_byn_minor, rate_date, is_manual = _account_reporting_values(
            db, account, balance_minor, as_of
        )
        result.append(
            {
                "id": account.id,
                "name": account.name,
                "account_type": account.account_type,
                "currency_code": account.currency_code,
                "opening_balance_minor": account.opening_balance_minor,
                "balance_minor": balance_minor,
                "balance_byn_minor": balance_byn_minor,
                "balance_byn_rate_date": rate_date,
                "balance_byn_is_manual_override": is_manual,
                "opening_date": account.opening_date,
                "is_active": account.is_active,
                "notes": account.notes,
            }
        )
    return result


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
    balance_byn_minor, rate_date, is_manual = _account_reporting_values(
        db, account, account.opening_balance_minor, datetime.now(ZoneInfo("Europe/Minsk")).date()
    )
    return {
        "id": account.id,
        "name": account.name,
        "account_type": account.account_type,
        "currency_code": account.currency_code,
        "opening_balance_minor": account.opening_balance_minor,
        "balance_minor": account.opening_balance_minor,
        "balance_byn_minor": balance_byn_minor,
        "balance_byn_rate_date": rate_date,
        "balance_byn_is_manual_override": is_manual,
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


@router.get("/export/json")
def export_json(db: Session = Depends(get_db)) -> Response:
    currencies = db.scalars(select(Currency).order_by(Currency.code)).all()
    accounts = db.scalars(select(Account).order_by(Account.created_at, Account.id)).all()
    categories = db.scalars(select(Category).order_by(Category.name, Category.id)).all()
    budgets = db.scalars(
        select(Budget)
        .options(selectinload(Budget.limits))
        .order_by(Budget.created_at, Budget.id)
    ).all()
    exchange_rates = db.scalars(
        select(ExchangeRate).order_by(ExchangeRate.rate_date, ExchangeRate.id)
    ).all()
    transactions = db.scalars(
        select(Transaction)
        .options(
            selectinload(Transaction.movements),
            selectinload(Transaction.allocations),
        )
        .order_by(Transaction.occurred_at, Transaction.created_at, Transaction.id)
    ).all()
    receipts = db.scalars(
        select(Receipt)
        .options(selectinload(Receipt.attachment), selectinload(Receipt.items))
        .order_by(Receipt.created_at, Receipt.id)
    ).all()

    account_names = {account.id: account.name for account in accounts}
    category_names = {category.id: category.name for category in categories}
    payload = {
        "schema_version": 1,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "base_currency_code": "BYN",
        "currencies": [
            {
                "code": item.code,
                "name": item.name,
                "symbol_key": item.symbol_key,
                "minor_units": item.minor_units,
                "is_active": item.is_active,
            }
            for item in currencies
        ],
        "accounts": [
            {
                "id": str(item.id),
                "name": item.name,
                "account_type": item.account_type,
                "currency_code": item.currency_code,
                "opening_balance_minor": item.opening_balance_minor,
                "opening_date": item.opening_date.isoformat(),
                "is_active": item.is_active,
                "notes": item.notes,
                "created_at": item.created_at.isoformat(),
                "version": item.version,
            }
            for item in accounts
        ],
        "categories": [
            {
                "id": str(item.id),
                "parent_id": str(item.parent_id) if item.parent_id else None,
                "name": item.name,
                "category_type": item.category_type,
                "icon": item.icon,
                "is_active": item.is_active,
            }
            for item in categories
        ],
        "budgets": [
            {
                "id": str(item.id),
                "name": item.name,
                "period_type": item.period_type,
                "start_date": item.start_date.isoformat(),
                "end_date": item.end_date.isoformat(),
                "currency_code": item.currency_code,
                "total_limit_minor": item.total_limit_minor,
                "is_active": item.is_active,
                "created_at": item.created_at.isoformat(),
                "version": item.version,
                "limits": [
                    {
                        "category_id": str(limit.category_id),
                        "category_name": category_names.get(limit.category_id),
                        "limit_minor": limit.limit_minor,
                    }
                    for limit in item.limits
                ],
            }
            for item in budgets
        ],
        "receipts": [
            {
                "id": str(item.id),
                "attachment_id": str(item.attachment_id),
                "original_filename": item.attachment.original_filename,
                "content_type": item.attachment.content_type,
                "size_bytes": item.attachment.size_bytes,
                "sha256": item.attachment.sha256,
                "archive_path": f"receipts/{item.id}/{item.attachment.original_filename}",
                "merchant_name": item.merchant_name,
                "purchased_at": item.purchased_at.isoformat() if item.purchased_at else None,
                "local_date": item.local_date.isoformat() if item.local_date else None,
                "time_zone": item.time_zone,
                "currency_code": item.currency_code,
                "total_minor": item.total_minor,
                "status": item.status,
                "ocr_status": item.ocr_status,
                "ocr_provider": item.ocr_provider,
                "ocr_error": item.ocr_error,
                "transaction_id": str(item.transaction_id) if item.transaction_id else None,
                "created_at": item.created_at.isoformat(),
                "version": item.version,
                "items": [
                    {
                        "id": str(receipt_item.id),
                        "position": receipt_item.position,
                        "name": receipt_item.name,
                        "quantity": str(receipt_item.quantity),
                        "unit": receipt_item.unit,
                        "unit_price_minor": receipt_item.unit_price_minor,
                        "discount_minor": receipt_item.discount_minor,
                        "total_minor": receipt_item.total_minor,
                        "category_id": (
                            str(receipt_item.category_id) if receipt_item.category_id else None
                        ),
                        "category_source": receipt_item.category_source,
                        "confidence": (
                            str(receipt_item.confidence)
                            if receipt_item.confidence is not None
                            else None
                        ),
                    }
                    for receipt_item in item.items
                ],
            }
            for item in receipts
        ],
        "exchange_rates": [
            {
                "id": str(item.id),
                "base_currency": item.base_currency,
                "quote_currency": item.quote_currency,
                "rate": str(item.rate),
                "rate_date": item.rate_date.isoformat(),
                "source": item.source,
                "is_manual_override": item.is_manual_override,
                "note": item.note,
                "created_at": item.created_at.isoformat(),
            }
            for item in exchange_rates
        ],
        "transactions": [
            {
                "id": str(item.id),
                "transaction_type": item.transaction_type,
                "status": item.status,
                "occurred_at": item.occurred_at.isoformat(),
                "local_date": item.local_date.isoformat(),
                "time_zone": item.time_zone,
                "description": item.description,
                "source": item.source,
                "created_at": item.created_at.isoformat(),
                "posted_at": item.posted_at.isoformat() if item.posted_at else None,
                "version": item.version,
                "exchange_source_amount_minor": item.exchange_source_amount_minor,
                "exchange_target_amount_minor": item.exchange_target_amount_minor,
                "exchange_rate": (
                    str(item.exchange_rate) if item.exchange_rate is not None else None
                ),
                "exchange_fee_minor": item.exchange_fee_minor,
                "exchange_fee_currency_code": item.exchange_fee_currency_code,
                "movements": [
                    {
                        "id": str(movement.id),
                        "account_id": str(movement.account_id),
                        "account_name": account_names.get(movement.account_id),
                        "amount_minor": movement.amount_minor,
                        "currency_code": movement.currency_code,
                    }
                    for movement in item.movements
                ],
                "allocations": [
                    {
                        "id": str(allocation.id),
                        "category_id": str(allocation.category_id),
                        "category_name": category_names.get(allocation.category_id),
                        "direction": allocation.direction,
                        "amount_minor": allocation.amount_minor,
                        "currency_code": allocation.currency_code,
                    }
                    for allocation in item.allocations
                ],
            }
            for item in transactions
        ],
    }
    filename = f"fincore-backup-{datetime.now(timezone.utc):%Y%m%d}.json"
    return Response(
        content=json.dumps(payload, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )




@router.get("/export/archive.zip")
def export_archive(db: Session = Depends(get_db)) -> StreamingResponse:
    receipts = db.scalars(
        select(Receipt)
        .options(selectinload(Receipt.attachment))
        .order_by(Receipt.created_at, Receipt.id)
    ).all()
    json_export = export_json(db)
    archive = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024, mode="w+b")
    try:
        with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.writestr("fincore-backup.json", json_export.body)
            for receipt in receipts:
                attachment = receipt.attachment
                if attachment is None:
                    raise HTTPException(status_code=409, detail="У чека отсутствует файл.")
                try:
                    content = read_receipt_file(attachment.storage_key)
                except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Оригинал чека {receipt.id} недоступен в хранилище.",
                    ) from exc
                archive_path = (
                    f"receipts/{receipt.id}/{attachment.original_filename}"
                )
                bundle.writestr(archive_path, content)
        archive.seek(0)
    except Exception:
        archive.close()
        raise

    def stream_archive():
        try:
            while chunk := archive.read(1024 * 1024):
                yield chunk
        finally:
            archive.close()

    filename = f"fincore-archive-{datetime.now(timezone.utc):%Y%m%d}.zip"
    return StreamingResponse(
        stream_archive(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/export/transactions.csv")
def export_transactions_csv(db: Session = Depends(get_db)) -> Response:
    accounts = db.scalars(select(Account)).all()
    categories = db.scalars(select(Category)).all()
    account_names = {item.id: item.name for item in accounts}
    category_names = {item.id: item.name for item in categories}
    transactions = db.scalars(
        select(Transaction)
        .options(
            selectinload(Transaction.movements),
            selectinload(Transaction.allocations),
        )
        .order_by(Transaction.occurred_at, Transaction.created_at, Transaction.id)
    ).all()

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        [
            "transaction_id",
            "transaction_type",
            "status",
            "occurred_at",
            "local_date",
            "time_zone",
            "description",
            "source",
            "movements_json",
            "allocations_json",
            "exchange_source_amount_minor",
            "exchange_target_amount_minor",
            "exchange_rate",
            "exchange_fee_minor",
            "exchange_fee_currency_code",
        ]
    )
    for item in transactions:
        movements = [
            {
                "account_id": str(movement.account_id),
                "account_name": account_names.get(movement.account_id, ""),
                "amount_minor": movement.amount_minor,
                "currency_code": movement.currency_code,
            }
            for movement in item.movements
        ]
        allocations = [
            {
                "category_id": str(allocation.category_id),
                "category_name": category_names.get(allocation.category_id, ""),
                "direction": allocation.direction,
                "amount_minor": allocation.amount_minor,
                "currency_code": allocation.currency_code,
            }
            for allocation in item.allocations
        ]
        writer.writerow(
            [
                str(item.id),
                item.transaction_type,
                item.status,
                item.occurred_at.isoformat(),
                item.local_date.isoformat(),
                item.time_zone,
                item.description or "",
                item.source,
                json.dumps(movements, ensure_ascii=False, separators=(",", ":")),
                json.dumps(allocations, ensure_ascii=False, separators=(",", ":")),
                item.exchange_source_amount_minor or "",
                item.exchange_target_amount_minor or "",
                str(item.exchange_rate) if item.exchange_rate is not None else "",
                item.exchange_fee_minor,
                item.exchange_fee_currency_code or "",
            ]
        )

    filename = f"fincore-transactions-{datetime.now(timezone.utc):%Y%m%d}.csv"
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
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


@router.post(
    "/exchanges",
    response_model=TransactionRead,
    status_code=status.HTTP_201_CREATED,
)
def create_exchange(
    payload: ExchangeCreate,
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

    source = db.get(Account, payload.source_account_id)
    target = db.get(Account, payload.target_account_id)
    if source is None or not source.is_active:
        raise HTTPException(status_code=404, detail="Счёт списания не найден или отключён.")
    if target is None or not target.is_active:
        raise HTTPException(status_code=404, detail="Счёт зачисления не найден или отключён.")
    if source.id == target.id:
        raise HTTPException(status_code=422, detail="Для обмена нужны два разных счёта.")
    if source.currency_code == target.currency_code:
        raise HTTPException(
            status_code=422,
            detail="Валюты счетов совпадают. Используйте обычный перевод.",
        )
    if (
        payload.source_amount_minor + payload.fee_amount_minor > 9_223_372_036_854_775_807
        or payload.target_amount_minor > 9_223_372_036_854_775_807
    ):
        raise HTTPException(status_code=422, detail="Сумма списания превышает допустимый предел.")

    source_currency = db.get(Currency, source.currency_code)
    target_currency = db.get(Currency, target.currency_code)
    if (
        source_currency is None
        or target_currency is None
        or not source_currency.is_active
        or not target_currency.is_active
    ):
        raise HTTPException(status_code=422, detail="Валюта одного из счетов не найдена.")

    fee_allocation: CategoryAllocation | None = None
    if payload.fee_amount_minor > 0:
        fee_category = db.get(Category, payload.fee_category_id)
        if fee_category is None or not fee_category.is_active:
            raise HTTPException(
                status_code=404,
                detail="Категория комиссии не найдена или отключена.",
            )
        if fee_category.category_type != "expense":
            raise HTTPException(
                status_code=422,
                detail="Комиссия должна относиться к категории расходов.",
            )
        fee_allocation = CategoryAllocation(
            category_id=fee_category.id,
            direction="expense",
            amount_minor=payload.fee_amount_minor,
            currency_code=source.currency_code,
        )

    source_major = Decimal(payload.source_amount_minor) / (
        Decimal(10) ** source_currency.minor_units
    )
    target_major = Decimal(payload.target_amount_minor) / (
        Decimal(10) ** target_currency.minor_units
    )
    exchange_rate = (target_major / source_major).quantize(
        Decimal("0.000000000001"),
        rounding=ROUND_HALF_UP,
    )

    transaction = Transaction(
        transaction_type="fx_exchange",
        status="posted",
        occurred_at=payload.occurred_at,
        local_date=payload.local_date,
        time_zone=payload.time_zone,
        description=payload.description,
        source="manual",
        posted_at=datetime.now(timezone.utc),
        exchange_source_amount_minor=payload.source_amount_minor,
        exchange_target_amount_minor=payload.target_amount_minor,
        exchange_rate=exchange_rate,
        exchange_fee_minor=payload.fee_amount_minor,
        exchange_fee_currency_code=source.currency_code,
    )
    transaction.movements = [
        AccountMovement(
            account_id=source.id,
            amount_minor=-(payload.source_amount_minor + payload.fee_amount_minor),
            currency_code=source.currency_code,
        ),
        AccountMovement(
            account_id=target.id,
            amount_minor=payload.target_amount_minor,
            currency_code=target.currency_code,
        ),
    ]
    if fee_allocation is not None:
        transaction.allocations = [fee_allocation]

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



def _receipt_payload(db: Session, receipt: Receipt) -> dict[str, object]:
    attachment = receipt.attachment or db.get(Attachment, receipt.attachment_id)
    return {
        "id": receipt.id,
        "version": receipt.version,
        "attachment_id": receipt.attachment_id,
        "original_filename": attachment.original_filename if attachment else "receipt",
        "content_type": attachment.content_type if attachment else "application/octet-stream",
        "size_bytes": attachment.size_bytes if attachment else 0,
        "merchant_name": receipt.merchant_name,
        "purchased_at": receipt.purchased_at,
        "local_date": receipt.local_date,
        "time_zone": receipt.time_zone,
        "currency_code": receipt.currency_code,
        "total_minor": receipt.total_minor,
        "status": receipt.status,
        "ocr_status": receipt.ocr_status,
        "ocr_provider": receipt.ocr_provider,
        "ocr_error": receipt.ocr_error,
        "ai_model": receipt.ai_model,
        "analyzed_at": receipt.analyzed_at,
        "recognition_data": receipt.recognition_data,
        "transaction_id": receipt.transaction_id,
        "created_at": receipt.created_at,
        "items": [
            {
                "id": item.id,
                "version": item.version,
                "position": item.position,
                "name": item.name,
                "quantity": item.quantity,
                "unit": item.unit,
                "unit_price_minor": item.unit_price_minor,
                "discount_minor": item.discount_minor,
                "total_minor": item.total_minor,
                "category_id": item.category_id,
                "category_source": item.category_source,
                "confidence": item.confidence,
            }
            for item in sorted(receipt.items, key=lambda value: value.position)
        ],
    }


def _load_receipt(
    db: Session,
    receipt_id: UUID,
    *,
    for_update: bool = False,
) -> Receipt | None:
    statement = (
        select(Receipt)
        .options(selectinload(Receipt.attachment), selectinload(Receipt.items))
        .where(Receipt.id == receipt_id)
    )
    if for_update:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _require_receipt_version(receipt: Receipt, expected_version: int) -> None:
    if receipt.version != expected_version:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Чек изменён на другом устройстве (текущая версия {receipt.version}, "
                f"ваша версия {expected_version}). Обновите данные и повторите действие."
            ),
        )


def _validate_receipt_item_category(db: Session, category_id: UUID | None) -> None:
    if category_id is None:
        return
    category = db.get(Category, category_id)
    if category is None or not category.is_active:
        raise HTTPException(status_code=422, detail="Категория позиции не найдена или отключена.")
    if category.category_type != "expense":
        raise HTTPException(
            status_code=422,
            detail="Позицию чека можно отнести только к категории расходов.",
        )


@router.post(
    "/receipts/upload",
    response_model=ReceiptRead,
    status_code=status.HTTP_201_CREATED,
)
async def upload_receipt(
    response: Response,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    data = await file.read(MAX_RECEIPT_UPLOAD_BYTES + 1)
    await file.close()
    if not data:
        raise HTTPException(status_code=422, detail="Файл пуст.")
    if len(data) > MAX_RECEIPT_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Размер файла превышает 15 МБ.")

    content_type = detect_receipt_content_type(data)
    if content_type is None:
        raise HTTPException(
            status_code=415,
            detail="Поддерживаются PDF, JPEG, PNG, WebP и HEIC.",
        )

    digest = hashlib.sha256(data).hexdigest()
    existing_attachment = db.scalar(
        select(Attachment).where(Attachment.sha256 == digest)
    )
    if existing_attachment is not None:
        existing_receipt = (
            _load_receipt(db, existing_attachment.receipt.id)
            if existing_attachment.receipt
            else None
        )
        if existing_receipt is None:
            raise HTTPException(status_code=409, detail="Файл уже загружен без записи чека.")
        if response is not None:
            response.status_code = status.HTTP_200_OK
        return _receipt_payload(db, existing_receipt)

    try:
        storage_key = store_receipt_file(data, content_type)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(status_code=503, detail="Не удалось сохранить файл чека.") from exc
    attachment = Attachment(
        original_filename=normalize_original_filename(file.filename),
        content_type=content_type,
        size_bytes=len(data),
        sha256=digest,
        storage_key=storage_key,
    )
    receipt = Receipt(
        attachment=attachment,
        status="uploaded",
        ocr_status="not_started",
    )
    db.add(receipt)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        delete_receipt_file(storage_key)
        existing_attachment = db.scalar(
            select(Attachment).where(Attachment.sha256 == digest)
        )
        if existing_attachment is None or existing_attachment.receipt is None:
            raise
        existing_receipt = _load_receipt(db, existing_attachment.receipt.id)
        if response is not None:
            response.status_code = status.HTTP_200_OK
        return _receipt_payload(db, existing_receipt)
    except Exception:
        db.rollback()
        delete_receipt_file(storage_key)
        raise

    loaded_receipt = _load_receipt(db, receipt.id)
    return _receipt_payload(db, loaded_receipt)


def _receipt_amount_minor(value: object, minor_units: int) -> int | None:
    if value is None:
        return None
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Invalid monetary amount from receipt analysis.")
    return int(
        (amount * (Decimal(10) ** minor_units)).quantize(
            Decimal("1"),
            rounding=ROUND_HALF_UP,
        )
    )


@router.post("/receipts/{receipt_id}/analyze", response_model=ReceiptRead)
def analyze_uploaded_receipt(
    receipt_id: UUID,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    receipt = _load_receipt(db, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    if receipt.status in {"confirmed", "rejected"}:
        raise HTTPException(status_code=409, detail="Закрытый чек нельзя распознавать повторно.")
    if receipt.ocr_status == "pending":
        started_at = receipt.analysis_started_at
        if started_at is not None and started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=timezone.utc)
        if started_at is None or (
            datetime.now(timezone.utc) - started_at
        ).total_seconds() < 600:
            raise HTTPException(status_code=409, detail="Распознавание этого чека уже выполняется.")
    if receipt.ocr_status == "completed" and not force:
        return _receipt_payload(db, receipt)

    attachment = receipt.attachment or db.get(Attachment, receipt.attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="Файл чека не найден.")
    try:
        file_data = read_receipt_file(attachment.storage_key)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail="Оригинал чека недоступен.") from exc

    receipt.ocr_status = "pending"
    receipt.analysis_started_at = datetime.now(timezone.utc)
    receipt.ocr_provider = "openai"
    receipt.ocr_error = None
    db.commit()

    categories = db.scalars(
        select(Category)
        .where(Category.is_active.is_(True), Category.category_type == "expense")
        .order_by(Category.name)
    ).all()
    category_rows = [{"id": str(item.id), "name": item.name} for item in categories]
    category_ids = {item.id for item in categories}

    try:
        result = analyze_receipt(file_data, attachment.content_type, category_rows)
        extracted = result.data
        warnings = [str(value)[:240] for value in extracted.get("warnings", [])[:20]]
        timezone_name = os.getenv("FINCORE_DEFAULT_TIME_ZONE", "Europe/Minsk").strip()
        try:
            receipt_zone = ZoneInfo(timezone_name)
        except (ValueError, KeyError) as exc:
            raise ReceiptAIError(
                "FINCORE_DEFAULT_TIME_ZONE содержит неверный часовой пояс."
            ) from exc

        currency_code = extracted.get("currency_code")
        currency = None
        if isinstance(currency_code, str):
            currency_code = currency_code.strip().upper()
            candidate = db.get(Currency, currency_code)
            if candidate is not None and candidate.is_active:
                currency = candidate
            else:
                warnings.append("Валюта не распознана или отсутствует в справочнике FinCore.")
        else:
            warnings.append("Не удалось определить валюту чека.")

        purchase_date = None
        purchased_at = None
        date_value = extracted.get("purchase_date")
        if date_value:
            try:
                purchase_date = date.fromisoformat(str(date_value))
            except ValueError:
                warnings.append("Дата покупки распознана некорректно.")
        time_value = extracted.get("purchase_time")
        if purchase_date is not None and time_value:
            try:
                purchase_time = time.fromisoformat(str(time_value))
                purchased_at = datetime.combine(
                    purchase_date,
                    purchase_time,
                    tzinfo=receipt_zone,
                )
            except ValueError:
                warnings.append("Время покупки распознано некорректно.")
        elif purchase_date is not None:
            warnings.append("Время покупки не указано. Заполните его перед проведением чека.")

        try:
            total_minor = (
                _receipt_amount_minor(extracted.get("total"), currency.minor_units)
                if currency is not None
                else None
            )
            if total_minor == 0:
                total_minor = None
        except (ValueError, ArithmeticError):
            total_minor = None
            warnings.append("Не удалось безопасно преобразовать итоговую сумму чека.")

        receipt.merchant_name = (
            str(extracted["merchant_name"]).strip()[:160]
            if extracted.get("merchant_name")
            else None
        )
        receipt.local_date = purchase_date
        receipt.purchased_at = purchased_at
        receipt.time_zone = timezone_name
        receipt.currency_code = currency.code if currency is not None else None
        receipt.total_minor = total_minor

        receipt.items.clear()
        item_totals: list[int] = []
        line_math_mismatches: list[int] = []
        for position, raw_item in enumerate(extracted.get("items", [])):
            name = str(raw_item.get("name", "")).strip()[:240]
            if not name:
                warnings.append(f"Позиция {position + 1}: отсутствует название.")
                continue
            try:
                quantity = Decimal(str(raw_item.get("quantity", "1")))
                if not quantity.is_finite() or quantity <= 0:
                    raise ValueError
            except (ValueError, ArithmeticError):
                quantity = Decimal("1")
                warnings.append(f"Позиция {position + 1}: количество требует проверки.")

            unit_price_minor = discount_minor = line_total_minor = None
            if currency is not None:
                try:
                    unit_price_minor = _receipt_amount_minor(
                        raw_item.get("unit_price"), currency.minor_units
                    )
                    discount_minor = _receipt_amount_minor(
                        raw_item.get("discount") or "0", currency.minor_units
                    )
                    line_total_minor = _receipt_amount_minor(
                        raw_item.get("total"), currency.minor_units
                    )
                except (ValueError, ArithmeticError):
                    warnings.append(f"Позиция {position + 1}: сумма требует ручной проверки.")
                if discount_minor is None:
                    discount_minor = 0

            category_id = None
            raw_category_id = raw_item.get("category_id")
            if raw_category_id:
                try:
                    candidate_id = UUID(str(raw_category_id))
                    if candidate_id in category_ids:
                        category_id = candidate_id
                    else:
                        warnings.append(
                            f"Позиция {position + 1}: категория не подтверждена справочником."
                        )
                except ValueError:
                    warnings.append(f"Позиция {position + 1}: категория не распознана.")

            learned_rule = find_receipt_category_rule(
                db,
                item_name=name,
                merchant_name=receipt.merchant_name,
            )
            category_source = "ai" if category_id is not None else None
            if learned_rule is not None:
                category_id = learned_rule.category_id
                category_source = "rule"

            try:
                confidence = Decimal(str(raw_item.get("confidence", 0)))
                if not confidence.is_finite() or confidence < 0 or confidence > 1:
                    raise ValueError
            except (ValueError, ArithmeticError):
                confidence = None
                warnings.append(f"Позиция {position + 1}: оценка уверенности некорректна.")

            if line_total_minor is not None:
                item_totals.append(line_total_minor)
                if unit_price_minor is not None and discount_minor is not None:
                    expected = (
                        quantity * Decimal(unit_price_minor) - Decimal(discount_minor)
                    ).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
                    if abs(expected - Decimal(line_total_minor)) > 1:
                        line_math_mismatches.append(position)

            receipt.items.append(
                ReceiptItem(
                    position=position,
                    name=name,
                    quantity=quantity,
                    unit=(str(raw_item["unit"]).strip()[:32] if raw_item.get("unit") else None),
                    unit_price_minor=unit_price_minor,
                    discount_minor=discount_minor if discount_minor is not None else 0,
                    total_minor=line_total_minor,
                    category_id=category_id,
                    category_source=category_source,
                    confidence=confidence,
                )
            )

        all_item_totals_present = (
            len(item_totals) == len(receipt.items) and bool(receipt.items)
        )
        item_sum_minor = sum(item_totals) if all_item_totals_present else None
        totals_match = (
            total_minor is not None
            and item_sum_minor is not None
            and item_sum_minor == total_minor
        )
        if total_minor is None:
            warnings.append("Итог чека не определён. Проверьте его вручную.")
        if not receipt.items:
            warnings.append("Товарные позиции не распознаны.")
        if not totals_match:
            warnings.append("Сумма позиций не совпадает с итогом чека или содержит пропуски.")
        if line_math_mismatches:
            warnings.append("В отдельных позициях цена, количество и скидка не сходятся.")

        receipt.ai_model = result.model
        receipt.analyzed_at = datetime.now(timezone.utc)
        receipt.analysis_started_at = None
        receipt.recognition_data = {
            "warnings": warnings[:30],
            "totals_match": totals_match,
            "item_sum_minor": item_sum_minor,
            "extracted_total_minor": total_minor,
            "line_math_mismatch_positions": line_math_mismatches,
            "response_id": result.response_id,
            "review_required": True,
        }
        receipt.ocr_status = "completed"
        receipt.ocr_error = None
        receipt.status = "needs_review"
        receipt.version += 1
        db.commit()
    except ReceiptAIUnavailable as exc:
        db.rollback()
        failed_receipt = _load_receipt(db, receipt_id)
        failed_receipt.ocr_status = "unavailable"
        failed_receipt.analysis_started_at = None
        failed_receipt.ocr_error = str(exc)
        db.commit()
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ReceiptAIError as exc:
        db.rollback()
        failed_receipt = _load_receipt(db, receipt_id)
        failed_receipt.ocr_status = "failed"
        failed_receipt.analysis_started_at = None
        failed_receipt.ocr_error = str(exc)
        db.commit()
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception:
        db.rollback()
        failed_receipt = _load_receipt(db, receipt_id)
        if failed_receipt is not None:
            failed_receipt.ocr_status = "failed"
            failed_receipt.analysis_started_at = None
            failed_receipt.ocr_error = "Не удалось обработать результат распознавания."
            db.commit()
        raise

    return _receipt_payload(db, _load_receipt(db, receipt_id))


@router.get("/receipts", response_model=list[ReceiptRead])
def list_receipts(db: Session = Depends(get_db)) -> list[dict[str, object]]:
    receipts = db.scalars(
        select(Receipt)
        .options(selectinload(Receipt.attachment), selectinload(Receipt.items))
        .order_by(Receipt.created_at.desc())
    ).all()
    return [_receipt_payload(db, receipt) for receipt in receipts]


@router.get("/receipts/{receipt_id}", response_model=ReceiptRead)
def get_receipt(receipt_id: UUID, db: Session = Depends(get_db)) -> dict[str, object]:
    receipt = _load_receipt(db, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    return _receipt_payload(db, receipt)


@router.get("/receipts/{receipt_id}/file")
def get_receipt_file(receipt_id: UUID, db: Session = Depends(get_db)) -> Response:
    receipt = db.get(Receipt, receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    attachment = db.get(Attachment, receipt.attachment_id)
    if attachment is None:
        raise HTTPException(status_code=404, detail="Файл чека не найден.")
    try:
        content = read_receipt_file(attachment.storage_key)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="Файл чека недоступен.") from exc
    return Response(
        content=content,
        media_type=attachment.content_type,
        headers={
            "Content-Disposition": "inline",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.patch("/receipts/{receipt_id}", response_model=ReceiptRead)
def update_receipt(
    receipt_id: UUID,
    payload: ReceiptUpdate,
    expected_version: int = Header(alias="If-Match", ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    receipt = _load_receipt(db, receipt_id, for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    _require_receipt_version(receipt, expected_version)
    if receipt.status in {"confirmed", "rejected"}:
        raise HTTPException(
            status_code=409,
            detail="Проведённый или отклонённый чек нельзя изменить.",
        )

    changes = payload.model_dump(exclude_unset=True)
    if "currency_code" in changes and changes["currency_code"] is not None:
        currency = db.get(Currency, changes["currency_code"])
        if currency is None or not currency.is_active:
            raise HTTPException(status_code=422, detail="Валюта чека неизвестна или отключена.")

    effective_purchased_at = changes.get("purchased_at", receipt.purchased_at)
    effective_local_date = changes.get("local_date", receipt.local_date)
    effective_time_zone = changes.get("time_zone", receipt.time_zone)
    if (
        effective_purchased_at is not None
        and effective_local_date is not None
        and effective_time_zone is not None
        and effective_purchased_at.astimezone(ZoneInfo(effective_time_zone)).date()
        != effective_local_date
    ):
        raise HTTPException(
            status_code=422,
            detail="Дата чека не совпадает с purchased_at в указанном часовом поясе.",
        )

    for field, value in changes.items():
        setattr(receipt, field, value)
    receipt.status = "needs_review"
    receipt.version += 1
    db.commit()
    return _receipt_payload(db, _load_receipt(db, receipt.id))


@router.post("/receipts/{receipt_id}/items", response_model=ReceiptRead)
def add_receipt_item(
    receipt_id: UUID,
    payload: ReceiptItemCreate,
    expected_version: int = Header(alias="If-Match", ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    receipt = _load_receipt(db, receipt_id, for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    _require_receipt_version(receipt, expected_version)
    if receipt.status in {"confirmed", "rejected"}:
        raise HTTPException(status_code=409, detail="Нельзя изменить закрытый чек.")
    _validate_receipt_item_category(db, payload.category_id)
    last_position = db.scalar(
        select(func.max(ReceiptItem.position)).where(ReceiptItem.receipt_id == receipt.id)
    )
    receipt.items.append(
        ReceiptItem(
            position=(last_position if last_position is not None else -1) + 1,
            name=payload.name,
            quantity=payload.quantity,
            unit=payload.unit,
            unit_price_minor=payload.unit_price_minor,
            discount_minor=payload.discount_minor,
            total_minor=payload.total_minor,
            category_id=payload.category_id,
            category_source="user" if payload.category_id is not None else None,
        )
    )
    if payload.category_id is not None:
        save_receipt_category_rule(
            db,
            item_name=payload.name,
            merchant_name=receipt.merchant_name,
            category_id=payload.category_id,
        )
    receipt.status = "needs_review"
    receipt.version += 1
    db.commit()
    return _receipt_payload(db, _load_receipt(db, receipt.id))


@router.patch("/receipts/{receipt_id}/items/{item_id}", response_model=ReceiptRead)
def update_receipt_item(
    receipt_id: UUID,
    item_id: UUID,
    payload: ReceiptItemUpdate,
    expected_version: int = Header(alias="If-Match", ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    receipt = _load_receipt(db, receipt_id, for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    _require_receipt_version(receipt, expected_version)
    if receipt.status in {"confirmed", "rejected"}:
        raise HTTPException(status_code=409, detail="Нельзя изменить закрытый чек.")
    item = next((entry for entry in receipt.items if entry.id == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Позиция чека не найдена.")

    changes = payload.model_dump(exclude_unset=True)
    if "category_id" in changes:
        _validate_receipt_item_category(db, changes["category_id"])
        item.category_source = "user" if changes["category_id"] is not None else None
    if "name" in changes and changes["name"] is not None:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise HTTPException(status_code=422, detail="Название позиции не может быть пустым.")
    for field, value in changes.items():
        setattr(item, field, value)
    if "category_id" in changes and changes["category_id"] is not None:
        save_receipt_category_rule(
            db,
            item_name=item.name,
            merchant_name=receipt.merchant_name,
            category_id=changes["category_id"],
        )
    receipt.status = "needs_review"
    receipt.version += 1
    db.commit()
    return _receipt_payload(db, _load_receipt(db, receipt.id))


@router.delete(
    "/receipts/{receipt_id}/items/{item_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_receipt_item(
    receipt_id: UUID,
    item_id: UUID,
    expected_version: int = Header(alias="If-Match", ge=1),
    db: Session = Depends(get_db),
) -> Response:
    receipt = _load_receipt(db, receipt_id, for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    _require_receipt_version(receipt, expected_version)
    if receipt.status in {"confirmed", "rejected"}:
        raise HTTPException(status_code=409, detail="Нельзя изменить закрытый чек.")
    item = next((entry for entry in receipt.items if entry.id == item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Позиция чека не найдена.")
    db.delete(item)
    receipt.status = "needs_review"
    receipt.version += 1
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/receipts/{receipt_id}/confirm", response_model=ReceiptRead)
def confirm_receipt(
    receipt_id: UUID,
    payload: ReceiptConfirmCreate,
    expected_version: int = Header(alias="If-Match", ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    receipt = _load_receipt(db, receipt_id, for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    if receipt.status == "confirmed" and receipt.transaction_id is not None:
        return _receipt_payload(db, receipt)
    _require_receipt_version(receipt, expected_version)
    if receipt.status == "rejected":
        raise HTTPException(status_code=409, detail="Отклонённый чек нельзя провести.")
    if not payload.reviewed:
        raise HTTPException(
            status_code=422,
            detail="Перед проведением подтвердите проверку всех данных и товарных позиций чека.",
        )
    if (
        receipt.purchased_at is None
        or receipt.local_date is None
        or receipt.time_zone is None
        or receipt.currency_code is None
        or receipt.total_minor is None
    ):
        raise HTTPException(status_code=422, detail="Заполните дату, валюту и итоговую сумму чека.")
    if (
        receipt.purchased_at.astimezone(ZoneInfo(receipt.time_zone)).date()
        != receipt.local_date
    ):
        raise HTTPException(status_code=422, detail="Дата чека не совпадает с часовым поясом.")
    account = db.get(Account, payload.account_id)
    if account is None or not account.is_active:
        raise HTTPException(status_code=404, detail="Счёт не найден или отключён.")
    if account.currency_code != receipt.currency_code:
        raise HTTPException(
            status_code=422,
            detail="Валюта счёта должна совпадать с валютой чека.",
        )
    if not receipt.items:
        raise HTTPException(status_code=422, detail="Добавьте товарные позиции чека.")

    allocations_by_category: dict[UUID, int] = defaultdict(int)
    item_total = 0
    for item in receipt.items:
        if item.total_minor is None or item.total_minor <= 0 or item.category_id is None:
            raise HTTPException(
                status_code=422,
                detail="У каждой позиции должна быть сумма и категория расходов.",
            )
        _validate_receipt_item_category(db, item.category_id)
        item_total += item.total_minor
        allocations_by_category[item.category_id] += item.total_minor
    if item_total != receipt.total_minor:
        raise HTTPException(
            status_code=422,
            detail="Сумма товарных позиций должна точно совпадать с итогом чека.",
        )

    idempotency_key = f"receipt-confirm-{receipt.id}"
    confirmation_payload = {
        "receipt_id": str(receipt.id),
        "account_id": str(account.id),
        "total_minor": receipt.total_minor,
        "version": receipt.version,
        "items": [
            [str(item.id), item.total_minor, str(item.category_id)]
            for item in receipt.items
        ],
    }
    request_hash = hashlib.sha256(
        json.dumps(confirmation_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    existing_record = db.get(IdempotencyRecord, idempotency_key)
    if existing_record is not None:
        if existing_record.request_hash != request_hash:
            raise HTTPException(status_code=409, detail="Чек уже проведён с другими данными.")
        existing_receipt = _load_receipt(db, receipt.id)
        if existing_receipt.status == "confirmed":
            return _receipt_payload(db, existing_receipt)
        raise HTTPException(status_code=409, detail="Найдена незавершённая запись проведения чека.")

    transaction = Transaction(
        transaction_type="expense",
        status="posted",
        occurred_at=receipt.purchased_at,
        local_date=receipt.local_date,
        time_zone=receipt.time_zone,
        description=f"Чек: {receipt.merchant_name}" if receipt.merchant_name else "Покупка по чеку",
        source="receipt",
        posted_at=datetime.now(timezone.utc),
    )
    transaction.movements = [
        AccountMovement(
            account_id=account.id,
            amount_minor=-receipt.total_minor,
            currency_code=receipt.currency_code,
        )
    ]
    transaction.allocations = [
        CategoryAllocation(
            category_id=category_id,
            direction="expense",
            amount_minor=amount_minor,
            currency_code=receipt.currency_code,
        )
        for category_id, amount_minor in allocations_by_category.items()
    ]
    db.add(transaction)
    receipt.status = "confirmed"
    receipt.transaction = transaction
    receipt.version += 1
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
        existing_receipt = _load_receipt(db, receipt.id)
        if existing_receipt is not None and existing_receipt.status == "confirmed":
            return _receipt_payload(db, existing_receipt)
        raise
    return _receipt_payload(db, _load_receipt(db, receipt.id))


@router.post("/receipts/{receipt_id}/reject", response_model=ReceiptRead)
def reject_receipt(
    receipt_id: UUID,
    expected_version: int = Header(alias="If-Match", ge=1),
    db: Session = Depends(get_db),
) -> dict[str, object]:
    receipt = _load_receipt(db, receipt_id, for_update=True)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Чек не найден.")
    _require_receipt_version(receipt, expected_version)
    if receipt.status == "confirmed":
        raise HTTPException(
            status_code=409,
            detail="Проведённый чек нельзя отклонить.",
        )
    receipt.status = "rejected"
    receipt.version += 1
    db.commit()
    return _receipt_payload(db, _load_receipt(db, receipt.id))