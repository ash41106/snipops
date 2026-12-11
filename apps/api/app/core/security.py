"""Password hashing (argon2id), JWT sessions and cookie helpers."""

from __future__ import annotations

import asyncio
import uuid
import weakref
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


# argon2 is deliberately slow and memory-hungry: run it off the event loop, a few at a time.
HASH_CONCURRENCY = 4
_gates: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = weakref.WeakKeyDictionary()


def _hash_gate() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    gate = _gates.get(loop)
    if gate is None:
        gate = _gates[loop] = asyncio.Semaphore(HASH_CONCURRENCY)
    return gate


async def hash_password_async(password: str) -> str:
    async with _hash_gate():
        return await asyncio.to_thread(hash_password, password)


async def verify_password_async(password: str, password_hash: str | None) -> bool:
    async with _hash_gate():
        return await asyncio.to_thread(verify_password, password, password_hash)


@dataclass(frozen=True)
class TokenClaims:
    user_id: uuid.UUID
    org_id: uuid.UUID
    role: str
    expires_at: datetime
    version: int = 0
    kind: str = "session"  # "session" (browser / login) or "api" (long-lived, for CI and agents)
    jti: str | None = None


def create_access_token(
    settings: Settings,
    *,
    user_id: uuid.UUID,
    org_id: uuid.UUID,
    role: str,
    ttl: timedelta | None = None,
    version: int = 0,
    kind: str = "session",
) -> tuple[str, datetime]:
    now = datetime.now(UTC)
    expires = now + (ttl if ttl is not None else timedelta(minutes=settings.jwt_ttl_minutes))
    payload = {
        "sub": str(user_id),
        "org": str(org_id),
        "role": role,
        "ver": version,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
        "jti": uuid.uuid4().hex,
    }
    if kind != "session":
        payload["kind"] = kind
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
            version=int(data.get("ver", 0)),
            kind=str(data.get("kind", "session")),
            jti=data.get("jti"),
        )
    except jwt.ExpiredSignatureError as exc:
        raise ApiError(401, "token_expired", "Session expired; please sign in again") from exc
    except (jwt.InvalidTokenError, ValueError, KeyError, TypeError) as exc:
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
