import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from pwdlib import PasswordHash
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.models.auth import AuthSession, AuthUser

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
password_hasher = PasswordHash.recommended()
SESSION_COOKIE = "fincore_session"
SESSION_TTL = timedelta(days=30)
COOKIE_SECURE = os.getenv("SESSION_COOKIE_SECURE", "false").lower() == "true"


class PasswordRequest(BaseModel):
    password: str = Field(min_length=12, max_length=128)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _issue_session(user: AuthUser, db: Session, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + SESSION_TTL
    db.add(
        AuthSession(
            user_id=user.id,
            token_hash=_token_digest(token),
            expires_at=expires_at,
        )
    )
    db.commit()
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=int(SESSION_TTL.total_seconds()),
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/api/v1",
    )


def get_current_session(
    session_token: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    db: Session = Depends(get_db),
) -> AuthSession:
    if not session_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Требуется авторизация.",
        )
    auth_session = db.scalar(
        select(AuthSession).where(AuthSession.token_hash == _token_digest(session_token))
    )
    now = datetime.now(timezone.utc)
    if auth_session is None or auth_session.revoked_at is not None:
        raise HTTPException(status_code=401, detail="Сессия недействительна.")
    expires_at = auth_session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        raise HTTPException(status_code=401, detail="Срок сессии истёк.")
    return auth_session


def require_auth(
    auth_session: AuthSession = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> AuthUser:
    user = db.get(AuthUser, auth_session.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Владелец не найден.")
    return user


@router.get("/status")
def auth_status(db: Session = Depends(get_db)) -> dict[str, bool]:
    owner_configured = db.scalar(select(AuthUser.id).limit(1)) is not None
    setup_enabled = os.getenv("FINCORE_ALLOW_SETUP", "false").lower() == "true"
    return {
        "owner_configured": owner_configured,
        "setup_enabled": setup_enabled and not owner_configured,
    }


@router.post("/setup", status_code=status.HTTP_201_CREATED)
def setup_owner(
    payload: PasswordRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    if os.getenv("FINCORE_ALLOW_SETUP", "false").lower() != "true":
        raise HTTPException(
            status_code=403,
            detail="Первичная настройка отключена. Включите её только в закрытой среде.",
        )

    existing_user = db.scalar(select(AuthUser.id).limit(1))
    if existing_user is not None:
        raise HTTPException(status_code=409, detail="Первичная настройка уже выполнена.")

    user = AuthUser(id=1, password_hash=password_hasher.hash(payload.password))
    db.add(user)
    try:
        db.flush()
        _issue_session(user, db, response)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Первичная настройка уже выполнена.") from exc
    return {"authenticated": True}


@router.post("/login")
def login(
    payload: PasswordRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    user = db.get(AuthUser, 1)
    if user is None or not password_hasher.verify(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Неверный пароль.")
    _issue_session(user, db, response)
    return {"authenticated": True}


@router.post("/logout")
def logout(
    response: Response,
    auth_session: AuthSession = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    auth_session.revoked_at = datetime.now(timezone.utc)
    db.commit()
    response.delete_cookie(
        key=SESSION_COOKIE,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/api/v1",
    )
    return {"authenticated": False}


@router.get("/me")
def get_me(user: AuthUser = Depends(require_auth)) -> dict[str, bool]:
    return {"authenticated": True, "owner_configured": user.id == 1}
