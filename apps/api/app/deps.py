"""Request authentication and RBAC dependencies."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.errors import ApiError, forbidden
from app.core.security import COOKIE_NAME, decode_access_token
from app.db.models import User
from app.db.session import tenant_session

ROLE_RANK = {"viewer": 1, "engineer": 2, "admin": 3}


@dataclass(frozen=True)
class Ctx:
    """Authenticated request context. Open a transaction with ``async with ctx.tx() as s``."""

    user_id: uuid.UUID
    org_id: uuid.UUID
    role: str
    email: str

    def tx(self) -> AbstractAsyncContextManager[AsyncSession]:
        return tenant_session(self.org_id)


def _extract_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get(COOKIE_NAME)


async def current_ctx(request: Request, settings: Settings = Depends(get_settings)) -> Ctx:
    token = _extract_token(request)
    if not token:
        raise ApiError(401, "not_authenticated", "Authentication required")
    claims = decode_access_token(settings, token)
    async with tenant_session(claims.org_id) as s:
        user = (
            await s.execute(select(User).where(User.id == claims.user_id, User.org_id == claims.org_id))
        ).scalar_one_or_none()
    if user is None:
        raise ApiError(401, "invalid_token", "Account no longer exists")
    if claims.kind == "api":
        # Long-lived API tokens survive sign-out; they end at expiry or when revoked explicitly.
        from app.services.api_tokens import is_revoked

        if await is_revoked(claims.org_id, claims.jti):
            raise ApiError(401, "token_revoked", "This API token was revoked")
        role = min(claims.role, user.role, key=lambda r: ROLE_RANK.get(r, 0))  # never above the user's role
        return Ctx(user_id=user.id, org_id=user.org_id, role=role, email=user.email)
    if claims.version != user.token_version:
        raise ApiError(401, "token_revoked", "Session ended; please sign in again")
    return Ctx(user_id=user.id, org_id=user.org_id, role=user.role, email=user.email)


def require_role(minimum: str) -> Callable[[Ctx], Awaitable[Ctx]]:
    async def dependency(ctx: Ctx = Depends(current_ctx)) -> Ctx:
        if ROLE_RANK.get(ctx.role, 0) < ROLE_RANK[minimum]:
            raise forbidden(f"The '{minimum}' role is required for this action")
        return ctx

    return dependency


viewer = Depends(require_role("viewer"))
engineer = Depends(require_role("engineer"))
admin = Depends(require_role("admin"))

