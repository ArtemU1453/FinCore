import json
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url, options_to_json
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.api.auth import _issue_session, get_current_session, require_auth
from app.api.deps import get_db
from app.models.auth import (
    AuthSession,
    AuthUser,
    PasskeyCredential,
    WebAuthnChallenge,
)

router = APIRouter(prefix="/api/v1/auth/passkeys", tags=["passkeys"])
RP_ID = os.getenv("WEBAUTHN_RP_ID", "localhost")
RP_NAME = os.getenv("WEBAUTHN_RP_NAME", "FinCore")
ORIGIN = os.getenv("WEBAUTHN_ORIGIN", "http://localhost:5173")
CHALLENGE_TTL = timedelta(minutes=5)


class CredentialRequest(BaseModel):
    challenge_id: UUID
    credential: dict[str, object]


class RegistrationVerifyRequest(CredentialRequest):
    name: str = Field(default="Мой Passkey", min_length=1, max_length=100)


def _new_challenge(
    db: Session,
    challenge: str,
    purpose: str,
    auth_session_id: UUID | None = None,
) -> WebAuthnChallenge:
    now = datetime.now(timezone.utc)
    db.execute(
        delete(WebAuthnChallenge).where(WebAuthnChallenge.expires_at < now)
    )
    record = WebAuthnChallenge(
        id=uuid4(),
        challenge=challenge,
        purpose=purpose,
        auth_session_id=auth_session_id,
        expires_at=now + CHALLENGE_TTL,
    )
    db.add(record)
    db.commit()
    return record


def _consume_challenge(
    db: Session,
    challenge_id: UUID,
    purpose: str,
    auth_session_id: UUID | None = None,
) -> str:
    record = db.scalar(
        select(WebAuthnChallenge)
        .where(WebAuthnChallenge.id == challenge_id)
        .with_for_update()
    )
    if record is None or record.purpose != purpose:
        raise HTTPException(
            status_code=400,
            detail="WebAuthn challenge отсутствует или уже использован.",
        )

    expires_at = record.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        db.delete(record)
        db.commit()
        raise HTTPException(status_code=400, detail="Срок действия WebAuthn challenge истёк.")

    if record.auth_session_id != auth_session_id:
        raise HTTPException(
            status_code=403,
            detail="WebAuthn challenge не принадлежит этой сессии.",
        )

    challenge = record.challenge
    db.delete(record)
    db.commit()
    return challenge


@router.get("")
def list_passkeys(
    db: Session = Depends(get_db),
    _user: AuthUser = Depends(require_auth),
) -> list[dict[str, object]]:
    credentials = db.scalars(
        select(PasskeyCredential).order_by(PasskeyCredential.created_at.desc())
    ).all()
    return [
        {
            "credential_id": item.credential_id,
            "name": item.name,
            "device_type": item.device_type,
            "backed_up": item.backed_up,
            "created_at": item.created_at,
            "last_used_at": item.last_used_at,
        }
        for item in credentials
    ]


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_passkey(
    credential_id: str,
    db: Session = Depends(get_db),
    _user: AuthUser = Depends(require_auth),
) -> Response:
    credential = db.scalar(
        select(PasskeyCredential)
        .where(PasskeyCredential.credential_id == credential_id)
        .with_for_update()
    )
    if credential is None:
        raise HTTPException(status_code=404, detail="Passkey не найден.")
    db.delete(credential)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/registration/options")
def registration_options(
    db: Session = Depends(get_db),
    auth_session: AuthSession = Depends(get_current_session),
    user: AuthUser = Depends(require_auth),
) -> dict[str, object]:
    if user.webauthn_user_handle is None:
        user.webauthn_user_handle = bytes_to_base64url(os.urandom(32))

    existing = db.scalars(select(PasskeyCredential)).all()
    options = generate_registration_options(
        rp_id=RP_ID,
        rp_name=RP_NAME,
        user_id=base64url_to_bytes(user.webauthn_user_handle),
        user_name="owner",
        user_display_name="FinCore owner",
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(item.credential_id))
            for item in existing
        ],
    )
    options_json = json.loads(options_to_json(options))
    challenge = _new_challenge(
        db,
        options_json["challenge"],
        "registration",
        auth_session.id,
    )
    return {"challenge_id": str(challenge.id), "options": options_json}


@router.post("/registration/verify", status_code=status.HTTP_201_CREATED)
def verify_registration(
    payload: RegistrationVerifyRequest,
    db: Session = Depends(get_db),
    auth_session: AuthSession = Depends(get_current_session),
    _user: AuthUser = Depends(require_auth),
) -> dict[str, object]:
    challenge = _consume_challenge(
        db,
        payload.challenge_id,
        "registration",
        auth_session.id,
    )
    try:
        verification = verify_registration_response(
            credential=payload.credential,
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=RP_ID,
            expected_origin=ORIGIN,
            require_user_verification=True,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Не удалось проверить регистрацию Passkey.",
        ) from exc

    credential_id = bytes_to_base64url(verification.credential_id)
    if db.scalar(
        select(PasskeyCredential.id).where(PasskeyCredential.credential_id == credential_id)
    ) is not None:
        raise HTTPException(status_code=409, detail="Этот Passkey уже зарегистрирован.")

    response_data = payload.credential.get("response")
    if not isinstance(response_data, dict):
        raise HTTPException(status_code=400, detail="Некорректный ответ Passkey.")
    transports = response_data.get("transports", [])
    db.add(
        PasskeyCredential(
            credential_id=credential_id,
            public_key=bytes_to_base64url(verification.credential_public_key),
            sign_count=verification.sign_count,
            transports=transports if isinstance(transports, list) else [],
            device_type=verification.credential_device_type.value,
            backed_up=verification.credential_backed_up,
            name=payload.name.strip() or "Мой Passkey",
        )
    )
    db.commit()
    return {"registered": True, "credential_id": credential_id}


@router.post("/authentication/options")
def authentication_options(db: Session = Depends(get_db)) -> dict[str, object]:
    credentials = db.scalars(select(PasskeyCredential)).all()
    if not credentials:
        raise HTTPException(status_code=404, detail="Passkey ещё не зарегистрирован.")

    options = generate_authentication_options(
        rp_id=RP_ID,
        allow_credentials=[
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(item.credential_id))
            for item in credentials
        ],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    options_json = json.loads(options_to_json(options))
    challenge = _new_challenge(db, options_json["challenge"], "authentication")
    return {"challenge_id": str(challenge.id), "options": options_json}


@router.post("/authentication/verify")
def verify_authentication(
    payload: CredentialRequest,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, bool]:
    challenge = _consume_challenge(
        db,
        payload.challenge_id,
        "authentication",
    )
    credential_id = payload.credential.get("id")
    if not isinstance(credential_id, str):
        raise HTTPException(status_code=400, detail="Некорректный идентификатор Passkey.")

    credential = db.scalar(
        select(PasskeyCredential).where(PasskeyCredential.credential_id == credential_id)
    )
    if credential is None:
        raise HTTPException(status_code=401, detail="Passkey не распознан.")

    try:
        verification = verify_authentication_response(
            credential=payload.credential,
            expected_challenge=base64url_to_bytes(challenge),
            expected_rp_id=RP_ID,
            expected_origin=ORIGIN,
            credential_public_key=base64url_to_bytes(credential.public_key),
            credential_current_sign_count=credential.sign_count,
            require_user_verification=True,
        )
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Проверка Passkey не пройдена.") from exc

    credential.sign_count = verification.new_sign_count
    credential.last_used_at = datetime.now(timezone.utc)
    db.commit()
    user = db.get(AuthUser, 1)
    if user is None:
        raise HTTPException(status_code=401, detail="Владелец не настроен.")
    _issue_session(user, db, response)
    return {"authenticated": True}
