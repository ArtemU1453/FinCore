import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_db
from app.db.base import Base
from app.main import app
from app.models.auth import AuthSession, AuthUser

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
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with TestingSessionLocal() as db:
        db.add(AuthUser(id=1, password_hash="test-hash"))
        db.commit()


def teardown_module() -> None:
    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def test_authentication_options_require_a_registered_passkey() -> None:
    response = client.post("/api/v1/auth/passkeys/authentication/options")
    assert response.status_code == 404


def test_registration_options_require_password_session() -> None:
    client.cookies.clear()
    response = client.post("/api/v1/auth/passkeys/registration/options")
    assert response.status_code == 401


def test_registration_options_return_platform_authenticator_challenge() -> None:
    # A password session is created directly for this API contract test.
    token = secrets.token_urlsafe(32)
    with TestingSessionLocal() as db:
        db.add(
            AuthSession(
                user_id=1,
                token_hash=hashlib.sha256(token.encode()).hexdigest(),
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            )
        )
        db.commit()
    client.cookies.set("fincore_session", token, path="/api/v1")

    response = client.post("/api/v1/auth/passkeys/registration/options")
    assert response.status_code == 200
    payload = response.json()
    assert payload["challenge_id"]
    assert payload["options"]["rp"]["id"] == "localhost"
    assert payload["options"]["authenticatorSelection"]["authenticatorAttachment"] == "platform"
    assert payload["options"]["authenticatorSelection"]["userVerification"] == "required"
