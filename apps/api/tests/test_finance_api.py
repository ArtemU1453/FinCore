import csv
import io
import json
import os
from datetime import date, datetime, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.db.base import Base
from app.main import app
from app.models.ledger import Category, Currency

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

    json_response = client.get("/api/v1/export/json")
    assert json_response.status_code == 200
    assert "attachment;" in json_response.headers["content-disposition"]
    assert json_response.headers["cache-control"] == "no-store"
    backup = json_response.json()
    assert backup["schema_version"] == 1
    assert backup["base_currency_code"] == "BYN"
    assert any(account["id"] == account_id for account in backup["accounts"])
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
