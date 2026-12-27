import calendar
import csv
import io
import json
import os
import zipfile
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import routes as api_routes
from app.api.deps import get_db
from app.db.base import Base
from app.main import app
from app.models.ledger import (
    Account,
    Budget,
    Category,
    CategoryAllocation,
    Currency,
    ExchangeRate,
    Receipt,
    ReceiptItemCategoryRule,
)
from app.services.exchange_rates import get_effective_rate, sync_nbrb_rates
from app.services.receipt_ai import ReceiptAIResult
from app.services.receipt_learning import find_receipt_category_rule

engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def override_get_db():
    with TestingSessionLocal() as db:
        yield db


app.dependency_overrides[get_db] = override_get_db
client = TestClient(app)


def setup_function() -> None:
    app.dependency_overrides[get_db] = override_get_db
    os.environ["FINCORE_ALLOW_SETUP"] = "true"
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with TestingSessionLocal() as db:
        db.add_all(
            [
                Currency(code="BYN", name="Белорусский рубль", symbol_key="byn", minor_units=2),
                Currency(code="EUR", name="Евро", symbol_key="eur", minor_units=2),
            ]
        )
        db.commit()
    setup_response = client.post(
        "/api/v1/auth/setup",
        json={"password": "StrongTestPassphrase#2026"},
    )
    assert setup_response.status_code == 201


def teardown_module() -> None:
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def create_account(name: str = "Основной счёт") -> str:
    response = client.post(
        "/api/v1/accounts",
        json={
            "name": name,
            "account_type": "bank",
            "currency_code": "BYN",
            "opening_balance_minor": 100_000,
            "opening_date": date.today().isoformat(),
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


def test_sync_change_feed_supports_multiple_devices_and_versioned_updates() -> None:
    first_device = "iphone-14-device-sync-0001"
    second_device = "desktop-browser-sync-0001"
    for device_id in (first_device, second_device):
        registered = client.post(
            "/api/v1/sync/register",
            json={"device_id": device_id, "device_name": device_id},
        )
        assert registered.status_code == 200
        assert registered.json()["last_cursor"] == 0

    account_id = create_account("Счёт для синхронизации")
    first_page = client.get(
        "/api/v1/sync/pull",
        params={"device_id": first_device, "cursor": 0, "limit": 50},
    )
    second_page = client.get(
        "/api/v1/sync/pull",
        params={"device_id": second_device, "cursor": 0, "limit": 50},
    )
    assert first_page.status_code == 200
    assert second_page.status_code == 200
    first_changes = first_page.json()["changes"]
    assert any(
        item["entity_type"] == "accounts"
        and item["entity_id"] == account_id
        and item["operation"] == "upsert"
        and item["version"] == 1
        for item in first_changes
    )
    assert [item["cursor"] for item in first_changes] == sorted(
        item["cursor"] for item in first_changes
    )
    assert second_page.json()["changes"] == first_changes

    first_cursor = first_page.json()["next_cursor"]
    acknowledged = client.post(
        "/api/v1/sync/ack",
        json={"device_id": first_device, "cursor": first_cursor},
    )
    assert acknowledged.status_code == 200
    assert acknowledged.json()["last_cursor"] == first_cursor

    with TestingSessionLocal() as db:
        account = db.get(Account, UUID(account_id))
        assert account is not None
        account.name = "Счёт после изменения на другом устройстве"
        db.commit()
        assert account.version == 2

    updated_page = client.get(
        "/api/v1/sync/pull",
        params={"device_id": first_device, "cursor": first_cursor, "limit": 50},
    )
    assert updated_page.status_code == 200
    update = next(
        item for item in updated_page.json()["changes"]
        if item["entity_type"] == "accounts" and item["entity_id"] == account_id
    )
    assert update["version"] == 2
    assert update["payload"]["name"] == "Счёт после изменения на другом устройстве"

    invalid_ack = client.post(
        "/api/v1/sync/ack",
        json={"device_id": first_device, "cursor": 999_999},
    )
    assert invalid_ack.status_code == 409


def test_create_account_returns_opening_balance() -> None:
    account_id = create_account()
    response = client.get("/api/v1/accounts")

    assert response.status_code == 200
    assert response.json()[0]["id"] == account_id
    assert response.json()[0]["balance_minor"] == 100_000


def test_expense_decreases_balance_and_is_categorized() -> None:
    account_id = create_account()
    category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(Category(id=category_id, name="Продукты", category_type="expense"))
        db.commit()

    response = client.post(
        "/api/v1/transactions",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "transaction_type": "expense",
            "account_id": account_id,
            "amount_minor": 12_500,
            "currency_code": "BYN",
            "category_id": str(category_id),
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "local_date": date.today().isoformat(),
            "time_zone": "Europe/Minsk",
            "description": "Покупка продуктов",
        },
    )

    assert response.status_code == 201
    assert response.json()["status"] == "posted"
    assert response.json()["movements"][0]["amount_minor"] == -12_500
    assert client.get("/api/v1/accounts").json()[0]["balance_minor"] == 87_500


def test_transfer_moves_money_without_changing_combined_balance() -> None:
    source_id = create_account("Текущий")
    target_response = client.post(
        "/api/v1/accounts",
        json={
            "name": "Накопительный",
            "account_type": "savings",
            "currency_code": "BYN",
            "opening_balance_minor": 25_000,
            "opening_date": date.today().isoformat(),
        },
    )
    target_id = target_response.json()["id"]

    response = client.post(
        "/api/v1/transactions",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "transaction_type": "transfer",
            "account_id": source_id,
            "target_account_id": target_id,
            "amount_minor": 10_000,
            "currency_code": "BYN",
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "local_date": date.today().isoformat(),
            "time_zone": "Europe/Minsk",
        },
    )

    assert response.status_code == 201
    assert len(response.json()["movements"]) == 2
    account_rows = client.get("/api/v1/accounts").json()
    balances = {item["name"]: item["balance_minor"] for item in account_rows}
    assert balances == {"Накопительный": 35_000, "Текущий": 90_000}
    assert sum(balances.values()) == 125_000


def test_transaction_rejects_local_date_timezone_mismatch() -> None:
    account_id = create_account()
    response = client.post(
        "/api/v1/transactions",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "transaction_type": "expense",
            "account_id": account_id,
            "amount_minor": 100,
            "currency_code": "BYN",
            "category_id": str(uuid4()),
            "occurred_at": "2026-12-27T23:30:00+00:00",
            "local_date": "2026-12-27",
            "time_zone": "Europe/Minsk",
        },
    )
    assert response.status_code == 422


def test_transaction_rejects_mismatched_account_currency() -> None:
    account_id = create_account()
    response = client.post(
        "/api/v1/transactions",
        headers={"Idempotency-Key": str(uuid4())},
        json={
            "transaction_type": "expense",
            "account_id": account_id,
            "amount_minor": 100,
            "currency_code": "EUR",
            "category_id": str(uuid4()),
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "local_date": date.today().isoformat(),
            "time_zone": "Europe/Minsk",
        },
    )
    assert response.status_code == 422



def test_setup_is_one_time() -> None:
    response = client.post(
        "/api/v1/auth/setup",
        json={"password": "AnotherStrongPassphrase#2026"},
    )
    assert response.status_code == 409


def test_logout_revokes_session_and_login_restores_access() -> None:
    logout_response = client.post("/api/v1/auth/logout")
    assert logout_response.status_code == 200
    assert client.get("/api/v1/accounts").status_code == 401

    login_response = client.post(
        "/api/v1/auth/login",
        json={"password": "StrongTestPassphrase#2026"},
    )
    assert login_response.status_code == 200
    assert client.get("/api/v1/accounts").status_code == 200


def test_finance_endpoints_require_authentication() -> None:
    client.cookies.clear()
    response = client.get("/api/v1/accounts")
    assert response.status_code == 401
    login_response = client.post(
        "/api/v1/auth/login",
        json={"password": "StrongTestPassphrase#2026"},
    )
    assert login_response.status_code == 200



def test_owner_setup_requires_explicit_enable(monkeypatch) -> None:
    monkeypatch.setenv("FINCORE_ALLOW_SETUP", "false")
    response = client.post(
        "/api/v1/auth/setup",
        json={"password": "AnotherStrongPassphrase#2026"},
    )
    assert response.status_code == 403



def test_categories_can_be_created_and_listed() -> None:
    response = client.post(
        "/api/v1/categories",
        json={"name": "Продукты", "category_type": "expense"},
    )
    assert response.status_code == 201
    assert response.json()["name"] == "Продукты"

    categories = client.get("/api/v1/categories")
    assert categories.status_code == 200
    assert categories.json()[0]["category_type"] == "expense"



def test_transaction_idempotency_prevents_duplicate_posting() -> None:
    account_id = create_account()
    category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(Category(id=category_id, name="Транспорт", category_type="expense"))
        db.commit()

    payload = {
        "transaction_type": "expense",
        "account_id": account_id,
        "amount_minor": 5_500,
        "currency_code": "BYN",
        "category_id": str(category_id),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "local_date": date.today().isoformat(),
        "time_zone": "Europe/Minsk",
        "description": "Такси",
    }
    headers = {"Idempotency-Key": "offline-operation-00000001"}

    first = client.post("/api/v1/transactions", headers=headers, json=payload)
    second = client.post("/api/v1/transactions", headers=headers, json=payload)

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert client.get("/api/v1/accounts").json()[0]["balance_minor"] == 94_500


def test_idempotency_key_cannot_be_reused_for_different_payload() -> None:
    account_id = create_account()
    category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(Category(id=category_id, name="Связь", category_type="expense"))
        db.commit()

    headers = {"Idempotency-Key": "offline-operation-00000002"}
    payload = {
        "transaction_type": "expense",
        "account_id": account_id,
        "amount_minor": 1_000,
        "currency_code": "BYN",
        "category_id": str(category_id),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "local_date": date.today().isoformat(),
        "time_zone": "Europe/Minsk",
    }
    assert client.post("/api/v1/transactions", headers=headers, json=payload).status_code == 201
    payload["amount_minor"] = 2_000
    response = client.post("/api/v1/transactions", headers=headers, json=payload)
    assert response.status_code == 409



def test_manual_exports_include_full_transaction_movements_and_allocations() -> None:
    account_id = create_account("Основной BYN")
    category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(Category(id=category_id, name="Продукты", category_type="expense"))
        db.commit()

    occurred_at = datetime.now(timezone.utc)
    local_date = occurred_at.astimezone(ZoneInfo("Europe/Minsk")).date().isoformat()
    transaction_response = client.post(
        "/api/v1/transactions",
        headers={"Idempotency-Key": "export-test-operation-0001"},
        json={
            "transaction_type": "expense",
            "account_id": account_id,
            "amount_minor": 12_345,
            "currency_code": "BYN",
            "category_id": str(category_id),
            "occurred_at": occurred_at.isoformat(),
            "local_date": local_date,
            "time_zone": "Europe/Minsk",
            "description": "Покупка для экспорта",
        },
    )
    assert transaction_response.status_code == 201
    transaction_id = transaction_response.json()["id"]

    today = date.fromisoformat(local_date)
    month_start = today.replace(day=1)
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    budget_response = client.post(
        "/api/v1/budgets",
        json={
            "name": "Экспортируемый бюджет",
            "period_type": "monthly",
            "start_date": month_start.isoformat(),
            "end_date": month_end.isoformat(),
            "currency_code": "BYN",
            "total_limit_minor": 50_000,
            "limits": [{"category_id": str(category_id), "limit_minor": 20_000}],
        },
    )
    assert budget_response.status_code == 201
    budget_id = budget_response.json()["id"]

    json_response = client.get("/api/v1/export/json")
    assert json_response.status_code == 200
    assert "attachment;" in json_response.headers["content-disposition"]
    assert json_response.headers["cache-control"] == "no-store"
    backup = json_response.json()
    assert backup["schema_version"] == 1
    assert backup["base_currency_code"] == "BYN"
    assert any(account["id"] == account_id for account in backup["accounts"])
    exported_budget = next(item for item in backup["budgets"] if item["id"] == budget_id)
    assert exported_budget["total_limit_minor"] == 50_000
    assert exported_budget["limits"][0]["category_name"] == "Продукты"
    exported_transaction = next(
        item for item in backup["transactions"] if item["id"] == transaction_id
    )
    assert exported_transaction["movements"][0]["amount_minor"] == -12_345
    assert exported_transaction["allocations"][0]["category_name"] == "Продукты"

    csv_response = client.get("/api/v1/export/transactions.csv")
    assert csv_response.status_code == 200
    assert "attachment;" in csv_response.headers["content-disposition"]
    rows = list(
        csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig")))
    )
    exported_row = next(row for row in rows if row["transaction_id"] == transaction_id)
    movement_rows = json.loads(exported_row["movements_json"])
    allocation_rows = json.loads(exported_row["allocations_json"])
    assert movement_rows[0]["amount_minor"] == -12_345
    assert allocation_rows[0]["category_name"] == "Продукты"



def test_nbrb_sync_normalizes_scale_and_updates_existing_rates(monkeypatch) -> None:
    rate_day = date.today().isoformat()

    def fake_fetch_periodicity(periodicity: int) -> list[dict[str, object]]:
        if periodicity == 1:
            return [
                {
                    "Cur_Abbreviation": "EUR",
                    "Cur_Scale": 1,
                    "Cur_OfficialRate": "3.4000",
                    "Date": f"{rate_day}T00:00:00",
                },
                {
                    "Cur_Abbreviation": "JPY",
                    "Cur_Scale": 100,
                    "Cur_OfficialRate": "2.1000",
                    "Date": f"{rate_day}T00:00:00",
                },
            ]
        return [
            {
                "Cur_Abbreviation": "EUR",
                "Cur_Scale": 1,
                "Cur_OfficialRate": "3.5000",
                "Date": f"{rate_day}T00:00:00",
            },
            {
                "Cur_Abbreviation": "USD",
                "Cur_Scale": 1,
                "Cur_OfficialRate": "3.0000",
                "Date": f"{rate_day}T00:00:00",
            },
        ]

    monkeypatch.setattr(
        "app.services.exchange_rates._fetch_periodicity",
        fake_fetch_periodicity,
    )

    with TestingSessionLocal() as db:
        first = sync_nbrb_rates(db)
        assert first.received == 1
        assert first.inserted == 1
        assert first.updated == 0
        assert first.skipped == 2

        second = sync_nbrb_rates(db)
        assert second.received == 1
        assert second.inserted == 0
        assert second.updated == 1

        stored = db.query(ExchangeRate).filter_by(base_currency="EUR", quote_currency="BYN").all()
        assert len(stored) == 1
        assert stored[0].rate == Decimal("3.500000000000")


def test_manual_exchange_rate_override_takes_priority_and_keeps_history() -> None:
    rate_day = date.today()
    official = ExchangeRate(
        base_currency="EUR",
        quote_currency="BYN",
        rate=Decimal("3.500000000000"),
        rate_date=datetime.combine(rate_day, time.min, tzinfo=timezone.utc),
        source="NBRB",
        is_manual_override=False,
    )
    with TestingSessionLocal() as db:
        db.add(official)
        db.commit()

    first = client.post(
        "/api/v1/exchange-rates/overrides",
        json={
            "base_currency": "EUR",
            "rate": "3.750000000000",
            "rate_date": rate_day.isoformat(),
            "note": "Исправление по банковской выписке",
        },
    )
    assert first.status_code == 201
    assert first.json()["is_manual_override"] is True
    assert first.json()["source"] == "manual"

    second = client.post(
        "/api/v1/exchange-rates/overrides",
        json={
            "base_currency": "EUR",
            "rate": "3.800000000000",
            "rate_date": rate_day.isoformat(),
            "note": "Уточнённый курс",
        },
    )
    assert second.status_code == 201

    response = client.get("/api/v1/exchange-rates", params={"as_of": rate_day.isoformat()})
    assert response.status_code == 200
    eur_rate = next(item for item in response.json() if item["base_currency"] == "EUR")
    assert eur_rate["rate"] == "3.800000000000"
    assert eur_rate["is_manual_override"] is True
    assert eur_rate["note"] == "Уточнённый курс"

    with TestingSessionLocal() as db:
        history = db.query(ExchangeRate).filter_by(base_currency="EUR", quote_currency="BYN").all()
        assert len(history) == 3


def test_effective_exchange_rate_supports_inverse_and_byn_cross_rates() -> None:
    rate_day = date.today()
    with TestingSessionLocal() as db:
        db.add_all(
            [
                ExchangeRate(
                    base_currency="EUR",
                    quote_currency="BYN",
                    rate=Decimal("3.600000000000"),
                    rate_date=datetime.combine(rate_day, time.min, tzinfo=timezone.utc),
                    source="NBRB",
                    is_manual_override=False,
                ),
                ExchangeRate(
                    base_currency="USD",
                    quote_currency="BYN",
                    rate=Decimal("3.000000000000"),
                    rate_date=datetime.combine(rate_day, time.min, tzinfo=timezone.utc),
                    source="NBRB",
                    is_manual_override=False,
                ),
            ]
        )
        db.commit()

        inverse = get_effective_rate(db, "BYN", "EUR", rate_day)
        cross = get_effective_rate(db, "EUR", "USD", rate_day)

    assert inverse is not None
    assert abs(inverse - (Decimal("1") / Decimal("3.6"))) < Decimal("0.000000000001")
    assert cross is not None
    assert abs(cross - Decimal("1.2")) < Decimal("0.000000000001")



def test_account_reporting_balance_uses_effective_historical_byn_rate() -> None:
    rate_day = datetime.now(ZoneInfo("Europe/Minsk")).date()
    eur_account = client.post(
        "/api/v1/accounts",
        json={
            "name": "Евровый счёт",
            "account_type": "bank",
            "currency_code": "EUR",
            "opening_balance_minor": 10_000,
            "opening_date": rate_day.isoformat(),
        },
    )
    with TestingSessionLocal() as db:
        db.add(Currency(code="CAD", name="Канадский доллар", symbol_key="cad", minor_units=2))
        db.commit()

    unpriced_account = client.post(
        "/api/v1/accounts",
        json={
            "name": "Счёт без курса",
            "account_type": "bank",
            "currency_code": "CAD",
            "opening_balance_minor": 10_000,
            "opening_date": rate_day.isoformat(),
        },
    )
    assert eur_account.status_code == 201
    assert unpriced_account.status_code == 201

    with TestingSessionLocal() as db:
        db.add_all(
            [
                ExchangeRate(
                    base_currency="EUR",
                    quote_currency="BYN",
                    rate=Decimal("3.500000000000"),
                    rate_date=datetime.combine(rate_day, time.min, tzinfo=timezone.utc),
                    source="NBRB",
                    is_manual_override=False,
                ),
                ExchangeRate(
                    base_currency="EUR",
                    quote_currency="BYN",
                    rate=Decimal("3.750000000000"),
                    rate_date=datetime.combine(rate_day, time.min, tzinfo=timezone.utc),
                    source="manual",
                    is_manual_override=True,
                    note="Проверенный курс",
                ),
            ]
        )
        db.commit()

    response = client.get("/api/v1/accounts")
    assert response.status_code == 200
    accounts = {item["id"]: item for item in response.json()}
    eur = accounts[eur_account.json()["id"]]
    unpriced = accounts[unpriced_account.json()["id"]]

    assert eur["balance_minor"] == 10_000
    assert eur["balance_byn_minor"] == 37_500
    assert eur["balance_byn_rate_date"] == rate_day.isoformat()
    assert eur["balance_byn_is_manual_override"] is True
    assert unpriced["balance_byn_minor"] is None



def test_fx_exchange_posts_two_currencies_and_fee_once_with_idempotency() -> None:
    now = datetime.now(timezone.utc)
    local_date = now.astimezone(ZoneInfo("Europe/Minsk")).date()
    source_account = client.post(
        "/api/v1/accounts",
        json={
            "name": "Евровый счёт",
            "account_type": "bank",
            "currency_code": "EUR",
            "opening_balance_minor": 50_000,
            "opening_date": local_date.isoformat(),
        },
    )
    target_account_id = create_account("Счёт BYN")
    category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(Category(id=category_id, name="Банковские комиссии", category_type="expense"))
        db.commit()

    payload = {
        "source_account_id": source_account.json()["id"],
        "target_account_id": target_account_id,
        "source_amount_minor": 10_000,
        "target_amount_minor": 37_000,
        "fee_amount_minor": 100,
        "fee_category_id": str(category_id),
        "occurred_at": now.isoformat(),
        "local_date": local_date.isoformat(),
        "time_zone": "Europe/Minsk",
        "description": "Обмен EUR на BYN",
    }
    headers = {"Idempotency-Key": "fx-exchange-operation-0001"}

    first = client.post("/api/v1/exchanges", headers=headers, json=payload)
    second = client.post("/api/v1/exchanges", headers=headers, json=payload)

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    transaction = first.json()
    assert transaction["transaction_type"] == "fx_exchange"
    assert Decimal(str(transaction["exchange_rate"])) == Decimal("3.7")
    assert transaction["exchange_source_amount_minor"] == 10_000
    assert transaction["exchange_target_amount_minor"] == 37_000
    assert transaction["exchange_fee_minor"] == 100
    assert transaction["exchange_fee_currency_code"] == "EUR"

    movements = {item["account_id"]: item for item in transaction["movements"]}
    assert movements[source_account.json()["id"]]["amount_minor"] == -10_100
    assert movements[target_account_id]["amount_minor"] == 37_000

    accounts = {item["id"]: item for item in client.get("/api/v1/accounts").json()}
    assert accounts[source_account.json()["id"]]["balance_minor"] == 39_900
    assert accounts[target_account_id]["balance_minor"] == 137_000

    with TestingSessionLocal() as db:
        allocations = db.query(CategoryAllocation).filter_by(
            transaction_id=UUID(transaction["id"])
        ).all()
        assert len(allocations) == 1
        assert allocations[0].direction == "expense"
        assert allocations[0].amount_minor == 100

    backup = client.get("/api/v1/export/json").json()
    exported = next(item for item in backup["transactions"] if item["id"] == transaction["id"])
    assert exported["exchange_rate"] == "3.700000000000"
    assert exported["exchange_fee_minor"] == 100

    csv_response = client.get("/api/v1/export/transactions.csv")
    csv_rows = list(
        csv.DictReader(io.StringIO(csv_response.content.decode("utf-8-sig")))
    )
    csv_exchange = next(row for row in csv_rows if row["transaction_id"] == transaction["id"])
    assert csv_exchange["exchange_rate"] == "3.700000000000"
    assert csv_exchange["exchange_fee_minor"] == "100"


def test_fx_exchange_rejects_same_currency_accounts_and_missing_fee_category() -> None:
    first_account = create_account("Первый BYN")
    second_account = create_account("Второй BYN")
    now = datetime.now(timezone.utc)
    local_date = now.astimezone(ZoneInfo("Europe/Minsk")).date().isoformat()
    payload = {
        "source_account_id": first_account,
        "target_account_id": second_account,
        "source_amount_minor": 1_000,
        "target_amount_minor": 1_000,
        "fee_amount_minor": 0,
        "occurred_at": now.isoformat(),
        "local_date": local_date,
        "time_zone": "Europe/Minsk",
    }
    response = client.post(
        "/api/v1/exchanges",
        headers={"Idempotency-Key": "fx-exchange-same-currency"},
        json=payload,
    )
    assert response.status_code == 422

    payload["fee_amount_minor"] = 100
    response = client.post(
        "/api/v1/exchanges",
        headers={"Idempotency-Key": "fx-exchange-fee-no-category"},
        json=payload,
    )
    assert response.status_code == 422



def test_monthly_budget_tracks_expenses_and_category_limits() -> None:
    today = datetime.now(ZoneInfo("Europe/Minsk")).date()
    start_date = today.replace(day=1)
    end_date = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    account_id = create_account("Бюджетный счёт")
    category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(Category(id=category_id, name="Продукты", category_type="expense"))
        db.commit()

    now = datetime.now(timezone.utc)
    local_date = now.astimezone(ZoneInfo("Europe/Minsk")).date()
    transaction = client.post(
        "/api/v1/transactions",
        headers={"Idempotency-Key": "budget-expense-operation-0001"},
        json={
            "transaction_type": "expense",
            "account_id": account_id,
            "amount_minor": 10_000,
            "currency_code": "BYN",
            "category_id": str(category_id),
            "occurred_at": now.isoformat(),
            "local_date": local_date.isoformat(),
            "time_zone": "Europe/Minsk",
            "description": "Продукты",
        },
    )
    assert transaction.status_code == 201

    created = client.post(
        "/api/v1/budgets",
        json={
            "name": "Месячный бюджет",
            "period_type": "monthly",
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "currency_code": "BYN",
            "total_limit_minor": 100_000,
            "limits": [{"category_id": str(category_id), "limit_minor": 30_000}],
        },
    )
    assert created.status_code == 201
    budget = created.json()
    assert budget["total_spent_minor"] == 10_000
    assert budget["total_remaining_minor"] == 90_000
    assert budget["usage_percent"] == "10.00"
    assert budget["limits"][0]["spent_minor"] == 10_000
    assert budget["limits"][0]["remaining_minor"] == 20_000
    assert budget["limits"][0]["usage_percent"] == "33.33"
    assert budget["is_complete"] is True


def test_custom_budget_converts_historical_foreign_expenses_and_flags_missing_rates() -> None:
    now = datetime.now(timezone.utc)
    local_date = now.astimezone(ZoneInfo("Europe/Minsk")).date()
    account_eur = client.post(
        "/api/v1/accounts",
        json={
            "name": "EUR",
            "account_type": "bank",
            "currency_code": "EUR",
            "opening_balance_minor": 50_000,
            "opening_date": local_date.isoformat(),
        },
    )
    with TestingSessionLocal() as db:
        db.add(Currency(code="CAD", name="Канадский доллар", symbol_key="cad", minor_units=2))
        db.commit()
    account_cad = client.post(
        "/api/v1/accounts",
        json={
            "name": "CAD",
            "account_type": "bank",
            "currency_code": "CAD",
            "opening_balance_minor": 50_000,
            "opening_date": local_date.isoformat(),
        },
    )
    category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(
            Category(id=category_id, name="Покупки", category_type="expense")
        )
        db.add(
            ExchangeRate(
                base_currency="EUR",
                quote_currency="BYN",
                rate=Decimal("3.500000000000"),
                rate_date=datetime.combine(local_date, time.min, tzinfo=timezone.utc),
                source="NBRB",
                is_manual_override=False,
            )
        )
        db.commit()

    for account, currency, key in [
        (account_eur.json()["id"], "EUR", "budget-eur-expense-0001"),
        (account_cad.json()["id"], "CAD", "budget-cad-expense-0001"),
    ]:
        response = client.post(
            "/api/v1/transactions",
            headers={"Idempotency-Key": key},
            json={
                "transaction_type": "expense",
                "account_id": account,
                "amount_minor": 10_000,
                "currency_code": currency,
                "category_id": str(category_id),
                "occurred_at": now.isoformat(),
                "local_date": local_date.isoformat(),
                "time_zone": "Europe/Minsk",
                "description": f"Расход {currency}",
            },
        )
        assert response.status_code == 201

    created = client.post(
        "/api/v1/budgets",
        json={
            "name": "Произвольный период",
            "period_type": "custom",
            "start_date": local_date.isoformat(),
            "end_date": local_date.isoformat(),
            "currency_code": "BYN",
            "total_limit_minor": 100_000,
            "limits": [{"category_id": str(category_id), "limit_minor": 50_000}],
        },
    )
    assert created.status_code == 201
    budget = created.json()
    assert budget["period_type"] == "custom"
    assert budget["total_spent_minor"] == 35_000
    assert budget["total_remaining_minor"] == 65_000
    assert budget["unconverted_allocations"] == 1
    assert budget["is_complete"] is False
    assert budget["limits"][0]["spent_minor"] == 35_000


def test_monthly_budget_rejects_partial_calendar_month() -> None:
    response = client.post(
        "/api/v1/budgets",
        json={
            "name": "Неполный месяц",
            "period_type": "monthly",
            "start_date": "2026-12-02",
            "end_date": "2026-12-31",
            "currency_code": "BYN",
            "total_limit_minor": 10_000,
        },
    )
    assert response.status_code == 422



def test_analytics_aggregates_income_expenses_and_historical_currency_conversion() -> None:
    now = datetime.now(timezone.utc)
    local_date = now.astimezone(ZoneInfo("Europe/Minsk")).date()
    from_date = date(local_date.year, 1, 1)
    account_byn = create_account("Аналитика BYN")
    account_eur = client.post(
        "/api/v1/accounts",
        json={
            "name": "Аналитика EUR",
            "account_type": "bank",
            "currency_code": "EUR",
            "opening_balance_minor": 50_000,
            "opening_date": local_date.isoformat(),
        },
    )
    with TestingSessionLocal() as db:
        db.add(Currency(code="CAD", name="Канадский доллар", symbol_key="cad", minor_units=2))
        food_id = uuid4()
        salary_id = uuid4()
        db.add_all(
            [
                Category(id=food_id, name="Продукты", category_type="expense"),
                Category(id=salary_id, name="Зарплата", category_type="income"),
                ExchangeRate(
                    base_currency="EUR",
                    quote_currency="BYN",
                    rate=Decimal("3.500000000000"),
                    rate_date=datetime.combine(local_date, time.min, tzinfo=timezone.utc),
                    source="NBRB",
                    is_manual_override=False,
                ),
            ]
        )
        db.commit()

    operations = [
        {
            "transaction_type": "income",
            "account_id": account_byn,
            "amount_minor": 20_000,
            "currency_code": "BYN",
            "category_id": str(salary_id),
            "description": "Зарплата",
            "key": "analytics-income-00000001",
        },
        {
            "transaction_type": "expense",
            "account_id": account_byn,
            "amount_minor": 5_000,
            "currency_code": "BYN",
            "category_id": str(food_id),
            "description": "Покупки BYN",
            "key": "analytics-expense-byn-0001",
        },
        {
            "transaction_type": "expense",
            "account_id": account_eur.json()["id"],
            "amount_minor": 10_000,
            "currency_code": "EUR",
            "category_id": str(food_id),
            "description": "Покупки EUR",
            "key": "analytics-expense-eur-0001",
        },
    ]
    for item in operations:
        payload = {
            key: value
            for key, value in item.items()
            if key not in {"key"}
        }
        payload.update(
            {
                "occurred_at": now.isoformat(),
                "local_date": local_date.isoformat(),
                "time_zone": "Europe/Minsk",
            }
        )
        response = client.post(
            "/api/v1/transactions",
            headers={"Idempotency-Key": item["key"]},
            json=payload,
        )
        assert response.status_code == 201

    response = client.get(
        "/api/v1/analytics",
        params={
            "from": from_date.isoformat(),
            "to": local_date.isoformat(),
            "currency_code": "BYN",
        },
    )
    assert response.status_code == 200
    analytics = response.json()
    assert analytics["income_minor"] == 20_000
    assert analytics["expense_minor"] == 40_000
    assert analytics["net_minor"] == -20_000
    assert analytics["savings_rate_percent"] == "-100.00"
    assert analytics["unconverted_allocations"] == 0
    assert analytics["is_complete"] is True
    assert analytics["monthly"][-1]["period"] == local_date.strftime("%Y-%m")
    assert analytics["expense_categories"][0]["category_name"] == "Продукты"
    assert analytics["expense_categories"][0]["amount_minor"] == 40_000
    assert analytics["income_categories"][0]["amount_minor"] == 20_000

    with TestingSessionLocal() as db:
        db.add(Account(
            name="CAD без курса",
            account_type="bank",
            currency_code="CAD",
            opening_balance_minor=10_000,
            opening_date=local_date,
        ))
        db.commit()
        cad_account = db.query(Account).filter_by(name="CAD без курса").one()

    cad_expense = client.post(
        "/api/v1/transactions",
        headers={"Idempotency-Key": "analytics-expense-cad-0001"},
        json={
            "transaction_type": "expense",
            "account_id": str(cad_account.id),
            "amount_minor": 2_000,
            "currency_code": "CAD",
            "category_id": str(food_id),
            "occurred_at": now.isoformat(),
            "local_date": local_date.isoformat(),
            "time_zone": "Europe/Minsk",
            "description": "Покупки CAD",
        },
    )
    assert cad_expense.status_code == 201

    incomplete = client.get(
        "/api/v1/analytics",
        params={
            "from": from_date.isoformat(),
            "to": local_date.isoformat(),
            "currency_code": "BYN",
        },
    ).json()
    assert incomplete["unconverted_allocations"] == 1
    assert incomplete["is_complete"] is False
    assert incomplete["expense_minor"] == 40_000



def test_receipt_upload_deduplicates_and_serves_private_original_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_PATH", str(tmp_path))
    file_bytes = b"%PDF-1.7\nFinCore receipt test"
    first = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("магазин.pdf", file_bytes, "application/pdf")},
    )
    assert first.status_code == 201
    receipt = first.json()
    assert receipt["status"] == "uploaded"
    assert receipt["ocr_status"] == "not_started"
    assert receipt["original_filename"] == "магазин.pdf"
    assert receipt["size_bytes"] == len(file_bytes)

    duplicate = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("another-name.pdf", file_bytes, "application/pdf")},
    )
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == receipt["id"]

    downloaded = client.get(f"/api/v1/receipts/{receipt['id']}/file")
    assert downloaded.status_code == 200
    assert downloaded.content == file_bytes
    assert downloaded.headers["content-type"] == "application/pdf"

    listed = client.get("/api/v1/receipts")
    assert listed.status_code == 200
    assert len(listed.json()) == 1

    json_export = client.get("/api/v1/export/json").json()
    assert len(json_export["receipts"]) == 1
    assert json_export["receipts"][0]["id"] == receipt["id"]

    archive_response = client.get("/api/v1/export/archive.zip")
    assert archive_response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive_response.content)) as archive:
        assert "fincore-backup.json" in archive.namelist()
        assert f"receipts/{receipt['id']}/магазин.pdf" in archive.namelist()
        archive_manifest = json.loads(archive.read("fincore-backup.json"))
        assert archive_manifest["receipts"][0]["id"] == receipt["id"]


def test_receipt_review_confirms_itemized_expense_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_PATH", str(tmp_path))
    upload = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("receipt.jpg", b"\xff\xd8\xffimage-data", "image/jpeg")},
    )
    assert upload.status_code == 201
    receipt_id = upload.json()["id"]
    version = upload.json()["version"]
    account_id = create_account("Покупки по чекам")
    food_id = uuid4()
    household_id = uuid4()
    with TestingSessionLocal() as db:
        db.add_all(
            [
                Category(id=food_id, name="Продукты", category_type="expense"),
                Category(id=household_id, name="Дом", category_type="expense"),
            ]
        )
        db.commit()

    purchased_at = datetime.now(timezone.utc)
    local_date = purchased_at.astimezone(ZoneInfo("Europe/Minsk")).date()
    updated = client.patch(
        f"/api/v1/receipts/{receipt_id}",
        headers={"If-Match": str(version)},
        json={
            "merchant_name": "Магазин у дома",
            "purchased_at": purchased_at.isoformat(),
            "local_date": local_date.isoformat(),
            "time_zone": "Europe/Minsk",
            "currency_code": "BYN",
            "total_minor": 15_000,
        },
    )
    assert updated.status_code == 200
    version = updated.json()["version"]
    with TestingSessionLocal() as db:
        saved_receipt = db.get(Receipt, UUID(receipt_id))
        assert saved_receipt is not None
        assert saved_receipt.version == 2
    first_item = client.post(
        f"/api/v1/receipts/{receipt_id}/items",
        headers={"If-Match": str(version)},
        json={
            "name": "Молоко",
            "quantity": "2",
            "unit": "шт.",
            "unit_price_minor": 5_000,
            "discount_minor": 0,
            "total_minor": 10_000,
            "category_id": str(food_id),
        },
    )
    assert first_item.status_code == 200
    version = first_item.json()["version"]
    second_item = client.post(
        f"/api/v1/receipts/{receipt_id}/items",
        headers={"If-Match": str(version)},
        json={
            "name": "Хлеб",
            "quantity": "1",
            "unit": "шт.",
            "unit_price_minor": 5_000,
            "discount_minor": 0,
            "total_minor": 5_000,
            "category_id": str(household_id),
        },
    )
    assert second_item.status_code == 200
    version = second_item.json()["version"]

    stale_update = client.patch(
        f"/api/v1/receipts/{receipt_id}",
        headers={"If-Match": str(version - 2)},
        json={"merchant_name": "Старая версия"},
    )
    assert stale_update.status_code == 409

    unreviewed = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        headers={"If-Match": str(version)},
        json={"account_id": account_id},
    )
    assert unreviewed.status_code == 422

    mismatch = client.patch(
        f"/api/v1/receipts/{receipt_id}",
        headers={"If-Match": str(version)},
        json={"total_minor": 14_000},
    )
    assert mismatch.status_code == 200
    version = mismatch.json()["version"]
    invalid_confirm = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        headers={"If-Match": str(version)},
        json={"account_id": account_id, "reviewed": True},
    )
    assert invalid_confirm.status_code == 422

    corrected = client.patch(
        f"/api/v1/receipts/{receipt_id}",
        headers={"If-Match": str(version)},
        json={"total_minor": 15_000},
    )
    assert corrected.status_code == 200
    version = corrected.json()["version"]
    confirmed = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        headers={"If-Match": str(version)},
        json={"account_id": account_id, "reviewed": True},
    )
    repeated = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        headers={"If-Match": str(version)},
        json={"account_id": account_id, "reviewed": True},
    )
    assert confirmed.status_code == 200
    assert repeated.status_code == 200
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["transaction_id"] == repeated.json()["transaction_id"]

    transaction = client.get("/api/v1/transactions").json()[0]
    assert transaction["id"] == confirmed.json()["transaction_id"]
    assert transaction["transaction_type"] == "expense"
    assert transaction["source"] == "receipt"
    assert transaction["movements"][0]["amount_minor"] == -15_000

    with TestingSessionLocal() as db:
        allocations = db.query(CategoryAllocation).filter_by(
            transaction_id=UUID(transaction["id"])
        ).all()
        assert {item.category_id: item.amount_minor for item in allocations} == {
            food_id: 10_000,
            household_id: 5_000,
        }

    forbidden_update = client.patch(
        f"/api/v1/receipts/{receipt_id}",
        headers={"If-Match": str(version + 1)},
        json={"merchant_name": "Изменение после проведения"},
    )
    assert forbidden_update.status_code == 409


def test_receipt_upload_rejects_unsupported_and_oversized_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_PATH", str(tmp_path))
    unsupported = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("malware.exe", b"MZ-not-a-receipt", "application/octet-stream")},
    )
    assert unsupported.status_code == 415

    oversized = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("large.pdf", b"%PDF-" + b"x" * (15 * 1024 * 1024), "application/pdf")},
    )
    assert oversized.status_code == 413

def test_s3_receipt_storage_round_trip_and_server_side_encryption(monkeypatch) -> None:
    from io import BytesIO

    from app.services import receipt_storage

    class FakeS3Client:
        def __init__(self) -> None:
            self.objects: dict[tuple[str, str], tuple[bytes, str, str]] = {}

        def put_object(self, **kwargs) -> None:
            self.objects[(kwargs["Bucket"], kwargs["Key"])] = (
                kwargs["Body"],
                kwargs["ContentType"],
                kwargs["ServerSideEncryption"],
            )

        def get_object(self, **kwargs) -> dict[str, object]:
            body, _, _ = self.objects[(kwargs["Bucket"], kwargs["Key"])]
            return {"Body": BytesIO(body)}

        def delete_object(self, **kwargs) -> None:
            self.objects.pop((kwargs["Bucket"], kwargs["Key"]), None)

    fake = FakeS3Client()
    monkeypatch.setenv("FINCORE_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("FINCORE_S3_BUCKET", "fincore-private")
    monkeypatch.setenv("FINCORE_S3_REGION", "eu-central-1")
    monkeypatch.setattr(receipt_storage.boto3, "client", lambda *args, **kwargs: fake)

    key = receipt_storage.store_receipt_file(b"%PDF-test", "application/pdf")
    assert receipt_storage.read_receipt_file(key) == b"%PDF-test"
    assert fake.objects[("fincore-private", key)][1:] == ("application/pdf", "AES256")

    receipt_storage.delete_receipt_file(key)
    assert ("fincore-private", key) not in fake.objects


def test_s3_storage_requires_bucket(monkeypatch) -> None:
    from app.services import receipt_storage

    monkeypatch.setenv("FINCORE_STORAGE_BACKEND", "s3")
    monkeypatch.delenv("FINCORE_S3_BUCKET", raising=False)
    with pytest.raises(RuntimeError, match="FINCORE_S3_BUCKET"):
        receipt_storage.read_receipt_file("0" * 32 + ".pdf")


def test_receipt_category_correction_is_learned_and_scoped_to_merchant(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_PATH", str(tmp_path))
    upload = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("receipt.jpg", b"\xff\xd8\xffimage-data", "image/jpeg")},
    )
    assert upload.status_code == 201
    receipt_id = upload.json()["id"]
    version = upload.json()["version"]
    merchant = "Супермаркет У дома"
    updated = client.patch(
        f"/api/v1/receipts/{receipt_id}",
        headers={"If-Match": str(version)},
        json={"merchant_name": merchant},
    )
    assert updated.status_code == 200
    version = updated.json()["version"]

    first_category_id = uuid4()
    corrected_category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add_all(
            [
                Category(
                    id=first_category_id,
                    name="Продукты",
                    category_type="expense",
                ),
                Category(
                    id=corrected_category_id,
                    name="Бытовая химия",
                    category_type="expense",
                ),
            ]
        )
        db.commit()

    created = client.post(
        f"/api/v1/receipts/{receipt_id}/items",
        headers={"If-Match": str(version)},
        json={"name": "Средство для посуды", "category_id": str(first_category_id)},
    )
    assert created.status_code == 200
    version = created.json()["version"]
    item_id = created.json()["items"][0]["id"]
    assert created.json()["items"][0]["category_source"] == "user"

    corrected = client.patch(
        f"/api/v1/receipts/{receipt_id}/items/{item_id}",
        headers={"If-Match": str(version)},
        json={"category_id": str(corrected_category_id)},
    )
    assert corrected.status_code == 200
    assert corrected.json()["items"][0]["category_source"] == "user"

    with TestingSessionLocal() as db:
        rule = db.query(ReceiptItemCategoryRule).one()
        assert rule.name_key == "средство для посуды"
        assert rule.merchant_key == "супермаркет у дома"
        assert rule.category_id == corrected_category_id
        assert rule.confirmation_count == 1

        match = find_receipt_category_rule(
            db,
            item_name="  СРЕДСТВО   ДЛЯ ПОСУДЫ ",
            merchant_name="СУПЕРМАРКЕТ У ДОМА",
        )
        assert match is not None
        assert match.category_id == corrected_category_id

        other_merchant_match = find_receipt_category_rule(
            db,
            item_name="Средство для посуды",
            merchant_name="Другой магазин",
        )
        assert other_merchant_match is None


def test_receipt_analysis_applies_learned_category_over_ai_suggestion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_PATH", str(tmp_path))
    merchant = "Супермаркет У дома"
    first_category_id = uuid4()
    corrected_category_id = uuid4()
    with TestingSessionLocal() as db:
        db.add_all(
            [
                Category(
                    id=first_category_id,
                    name="Продукты",
                    category_type="expense",
                ),
                Category(
                    id=corrected_category_id,
                    name="Бытовая химия",
                    category_type="expense",
                ),
            ]
        )
        db.commit()

    first_upload = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("first.jpg", b"\xff\xd8\xffimage-data", "image/jpeg")},
    )
    assert first_upload.status_code == 201
    first_receipt_id = first_upload.json()["id"]
    version = first_upload.json()["version"]
    assert client.patch(
        f"/api/v1/receipts/{first_receipt_id}",
        headers={"If-Match": str(version)},
        json={"merchant_name": merchant},
    ).status_code == 200
    version += 1
    created_item = client.post(
        f"/api/v1/receipts/{first_receipt_id}/items",
        headers={"If-Match": str(version)},
        json={"name": "Средство для посуды", "category_id": str(first_category_id)},
    )
    assert created_item.status_code == 200
    version = created_item.json()["version"]
    item_id = created_item.json()["items"][0]["id"]
    correction = client.patch(
        f"/api/v1/receipts/{first_receipt_id}/items/{item_id}",
        headers={"If-Match": str(version)},
        json={"category_id": str(corrected_category_id)},
    )
    assert correction.status_code == 200

    second_upload = client.post(
        "/api/v1/receipts/upload",
        files={"file": ("second.jpg", b"\xff\xd8\xffsecond-image-data", "image/jpeg")},
    )
    assert second_upload.status_code == 201
    monkeypatch.setattr(
        api_routes,
        "analyze_receipt",
        lambda *_args: ReceiptAIResult(
            data={
                "merchant_name": merchant,
                "purchase_date": None,
                "purchase_time": None,
                "currency_code": "BYN",
                "total": "1.00",
                "items": [
                    {
                        "name": "Средство для посуды",
                        "quantity": "1",
                        "unit": "шт.",
                        "unit_price": "1.00",
                        "discount": "0",
                        "total": "1.00",
                        "category_id": str(first_category_id),
                        "confidence": 0.96,
                    }
                ],
                "warnings": [],
            },
            model="test-model",
            response_id="test-response",
        ),
    )
    analyzed = client.post(f"/api/v1/receipts/{second_upload.json()['id']}/analyze")
    assert analyzed.status_code == 200
    item = analyzed.json()["items"][0]
    assert item["category_id"] == str(corrected_category_id)
    assert item["category_source"] == "rule"



def test_budget_archive_rejects_stale_version() -> None:
    today = datetime.now(ZoneInfo("Europe/Minsk")).date()
    start_date = today.replace(day=1)
    end_date = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    created = client.post(
        "/api/v1/budgets",
        json={
            "name": "Проверка конфликта",
            "period_type": "monthly",
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "currency_code": "BYN",
            "total_limit_minor": 50_000,
            "limits": [],
        },
    )
    assert created.status_code == 201
    budget_id = created.json()["id"]
    assert created.json()["version"] == 1

    with TestingSessionLocal() as db:
        budget = db.get(Budget, UUID(budget_id))
        assert budget is not None
        budget.version = 2
        db.commit()

    stale_archive = client.delete(
        f"/api/v1/budgets/{budget_id}",
        headers={"If-Match": "1"},
    )
    assert stale_archive.status_code == 409

    current = client.get("/api/v1/budgets").json()
    current_budget = next(item for item in current if item["id"] == budget_id)
    assert current_budget["version"] == 2

    archived = client.delete(
        f"/api/v1/budgets/{budget_id}",
        headers={"If-Match": str(current_budget["version"])},
    )
    assert archived.status_code == 204
    assert all(item["id"] != budget_id for item in client.get("/api/v1/budgets").json())
