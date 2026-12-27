import base64
import os
from datetime import date, datetime, timezone
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.db.base import Base
from app.main import app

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
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/lS8AAAAASUVORK5CYII="
)


def setup_function() -> None:
    app.dependency_overrides[get_db] = override_get_db
    os.environ["FINCORE_ALLOW_SETUP"] = "true"
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    setup = client.post(
        "/api/v1/auth/setup",
        json={"password": "StrongTestPassphrase#2026"},
    )
    assert setup.status_code == 201
    with TestingSessionLocal() as db:
        from app.models.ledger import Currency

        db.add(Currency(code="BYN", name="Белорусский рубль", symbol_key="byn", minor_units=2))
        db.commit()


def teardown_module() -> None:
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def upload_receipt():
    return client.post(
        "/api/v1/attachments/upload",
        files={"file": ("Чек.png", PNG_BYTES, "image/png")},
    )


def create_receipt(total_minor: int = 5_000) -> str:
    uploaded = upload_receipt()
    assert uploaded.status_code == 201
    response = client.post(
        "/api/v1/receipts",
        json={
            "attachment_id": uploaded.json()["id"],
            "merchant": "Тестовый магазин",
            "currency_code": "BYN",
            "total_minor": total_minor,
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


def create_account() -> str:
    response = client.post(
        "/api/v1/accounts",
        json={
            "name": "Основной счёт",
            "account_type": "bank",
            "currency_code": "BYN",
            "opening_balance_minor": 10_000,
            "opening_date": date.today().isoformat(),
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


def create_category(name: str) -> str:
    response = client.post(
        "/api/v1/categories",
        json={"name": name, "category_type": "expense"},
    )
    assert response.status_code == 201
    return response.json()["id"]


def add_item(receipt_id: str, name: str, amount: int, category_id: str) -> None:
    response = client.post(
        f"/api/v1/receipts/{receipt_id}/items",
        json={
            "name": name,
            "quantity": "1",
            "unit_price_minor": amount,
            "gross_total_minor": amount,
            "discount_minor": 0,
            "final_total_minor": amount,
            "category_id": category_id,
            "review_status": "corrected",
        },
    )
    assert response.status_code == 201


def test_upload_validates_type_and_flags_duplicate(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_ROOT", str(tmp_path))
    first = upload_receipt()
    assert first.status_code == 201
    assert first.json()["mime_type"] == "image/png"
    assert first.json()["upload_status"] == "uploaded"

    second = upload_receipt()
    assert second.status_code == 201
    assert second.json()["duplicate_of"] == first.json()["id"]

    invalid = client.post(
        "/api/v1/attachments/upload",
        files={"file": ("notes.txt", b"not a receipt", "text/plain")},
    )
    assert invalid.status_code == 415


def test_receipt_is_not_posted_until_confirmed_and_totals_reconcile(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_ROOT", str(tmp_path))
    account_id = create_account()
    receipt_id = create_receipt(total_minor=5_000)

    before = client.get("/api/v1/accounts").json()[0]["balance_minor"]
    incomplete = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        json={
            "account_id": account_id,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "local_date": date.today().isoformat(),
            "time_zone": "UTC",
        },
    )
    assert incomplete.status_code == 422
    assert client.get("/api/v1/accounts").json()[0]["balance_minor"] == before

    category_id = create_category("Продукты")
    add_item(receipt_id, "Молоко", 4_000, category_id)
    wrong_total = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        json={
            "account_id": account_id,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "local_date": date.today().isoformat(),
            "time_zone": "UTC",
        },
    )
    assert wrong_total.status_code == 422
    assert client.get("/api/v1/accounts").json()[0]["balance_minor"] == before


def test_confirm_creates_one_movement_and_item_level_allocations(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("FINCORE_STORAGE_ROOT", str(tmp_path))
    account_id = create_account()
    receipt_id = create_receipt(total_minor=5_000)
    food_id = create_category("Продукты")
    home_id = create_category("Дом")
    add_item(receipt_id, "Хлеб", 3_000, food_id)
    add_item(receipt_id, "Салфетки", 2_000, home_id)

    confirmed = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        json={
            "account_id": account_id,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "local_date": date.today().isoformat(),
            "time_zone": "UTC",
        },
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["status"] == "posted"
    assert confirmed.json()["transaction_id"]

    account = client.get("/api/v1/accounts").json()[0]
    assert account["balance_minor"] == 5_000

    transactions = client.get("/api/v1/transactions").json()
    receipt_transaction = next(
        item for item in transactions
        if item["id"] == confirmed.json()["transaction_id"]
    )
    assert len(receipt_transaction["movements"]) == 1
    assert receipt_transaction["movements"][0]["amount_minor"] == -5_000

    repeated = client.post(
        f"/api/v1/receipts/{receipt_id}/confirm",
        json={
            "account_id": account_id,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "local_date": date.today().isoformat(),
            "time_zone": "UTC",
        },
    )
    assert repeated.status_code == 200
    assert repeated.json()["transaction_id"] == confirmed.json()["transaction_id"]
    assert len(client.get("/api/v1/transactions").json()) == 1

    from app.models.ledger import CategoryAllocation, Transaction

    with TestingSessionLocal() as db:
        transaction = db.get(Transaction, UUID(confirmed.json()["transaction_id"]))
        allocations = db.query(CategoryAllocation).filter_by(transaction_id=transaction.id).all()
        assert len(allocations) == 2
        assert sum(item.amount_minor for item in allocations) == 5_000
