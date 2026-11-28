"""Password hashing (argon2id), JWT sessions and cookie helpers."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Response

from app.core.config import Settings
from app.core.errors import ApiError

COOKIE_NAME = "snipops_session"
_hasher = PasswordHasher()
_DUMMY_HASH = _hasher.hash("snipops-dummy-password")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """Verifies against a dummy hash when the user is unknown to keep timing uniform."""
    try:
        ok = _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return ok and password_hash is not None


@dataclass(frozen=True)
class TokenClaims:
    user_id: uuid.UUID
    org_id: uuid.UUID
    role: str
    expires_at: datetime


def create_access_token(
    settings: Settings, *, user_id: uuid.UUID, org_id: uuid.UUID, role: str, ttl: timedelta | None = None
) -> tuple[str, datetime]:
    now = datetime.now(UTC)
    expires = now + (ttl if ttl is not None else timedelta(minutes=settings.jwt_ttl_minutes))
    payload = {
        "sub": str(user_id),
        "org": str(org_id),
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256"), expires


def decode_access_token(settings: Settings, token: str) -> TokenClaims:
    try:
        data = jwt.decode(
            token, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp", "sub", "org"]}
        )
        return TokenClaims(
            user_id=uuid.UUID(data["sub"]),
            org_id=uuid.UUID(data["org"]),
            role=str(data.get("role", "viewer")),
            expires_at=datetime.fromtimestamp(data["exp"], UTC),
        )
    except jwt.ExpiredSignatureError as exc:
        raise ApiError(401, "token_expired", "Session expired; please sign in again") from exc
    except (jwt.InvalidTokenError, ValueError, KeyError) as exc:
        raise ApiError(401, "invalid_token", "Invalid authentication token") from exc


def set_session_cookie(response: Response, settings: Settings, token: str, expires: datetime) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        expires=expires,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")
