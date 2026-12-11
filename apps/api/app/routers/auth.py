"""Authentication, demo session and demo reset."""

from __future__ import annotations

import uuid
from typing import Any, cast

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.core.errors import ApiError, conflict, forbidden
from app.core.rate_limit import (
    auth_rate_limit,
    check_account_attempt,
    clear_account_attempts,
    client_host,
)
from app.core.security import (
    clear_session_cookie,
    create_access_token,
    decode_access_token,
    hash_password_async,
    set_session_cookie,
    verify_password_async,
)
from app.db.models import Organization, OrgPolicy, User
from app.db.session import tenant_session
from app.db.system import find_user_by_email
from app.deps import Ctx, _extract_token, admin, current_ctx
from app.services import demo
from app.services.common import add_audit, get_org
from app.services.jobs import SCAN_LOCK, runner
from app.services.serializers import org_out, user_out
from app.services.validation import clean_text

router = APIRouter(tags=["auth"])


class RegisterBody(BaseModel):
    org_name: str = Field(max_length=120)
    full_name: str = Field(max_length=120)
    email: EmailStr
    password: str = Field(min_length=10, max_length=256)

    @field_validator("org_name")
    @classmethod
    def _org(cls, value: str) -> str:
        return clean_text(value, minimum=2)

    @field_validator("full_name")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_text(value, minimum=1)


class LoginBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class ChangePasswordBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=10, max_length=256)


def build_session(settings: Settings, user: User, org: Organization, response: Response) -> dict[str, Any]:
    token, expires = create_access_token(
        settings, user_id=user.id, org_id=user.org_id, role=user.role, version=user.token_version or 0
    )
    set_session_cookie(response, settings, token, expires)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires.isoformat(),
        "user": user_out(user),
        "org": org_out(org),
    }


@router.post("/auth/register", dependencies=[Depends(auth_rate_limit("register", "register_global_limit_per_minute"))])
async def register(body: RegisterBody, response: Response, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    email = body.email.lower()
    if await find_user_by_email(email) is not None:
        raise ApiError(409, "email_taken", "An account with this email already exists")
    org = Organization(
        id=uuid.uuid4(), name=body.org_name, slug=demo.slugify(body.org_name), external_id=demo.new_external_id()
    )
    user = User(
        id=uuid.uuid4(), org_id=org.id, email=email, password_hash=await hash_password_async(body.password),
        full_name=body.full_name, role="admin",
    )
    try:
        async with tenant_session(org.id) as s:
            s.add(org)
            await s.flush()
            s.add(user)
            s.add(OrgPolicy(org_id=org.id))
            await s.flush()
            add_audit(s, org_id=org.id, actor_user_id=user.id, action="user_registered", target_id=str(user.id))
    except IntegrityError as exc:
        raise ApiError(409, "email_taken", "An account with this email already exists") from exc
    return build_session(settings, user, org, response)


@router.post("/auth/login", dependencies=[Depends(auth_rate_limit("login"))])
async def login(
    body: LoginBody, request: Request, response: Response, settings: Settings = Depends(get_settings)
) -> dict[str, Any]:
    await check_account_attempt(body.email, client_host(request))
    record = await find_user_by_email(body.email)
    # Exactly one hash verification whether or not the account exists, so timing reveals nothing.
    valid = await verify_password_async(body.password, record.password_hash if record else None)
    if record is None or not valid:
        raise ApiError(401, "invalid_credentials", "Incorrect email or password")
    await clear_account_attempts(body.email, client_host(request))
    async with tenant_session(record.org_id) as s:
        user = (await s.execute(select(User).where(User.id == record.id, User.org_id == record.org_id))).scalar_one()
        org = await get_org(s, record.org_id)
        add_audit(s, org_id=org.id, actor_user_id=user.id, action="user_login", target_id=str(user.id))
    return build_session(settings, user, org, response)


@router.post("/auth/demo-session", dependencies=[Depends(auth_rate_limit("demo", "demo_global_limit_per_minute"))])
async def demo_session(response: Response, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    user, org, job_id = await demo.create_demo_workspace(settings)
    payload = build_session(settings, user, org, response)
    payload["initial_scan_job_id"] = str(job_id)
    return payload


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, response: Response, settings: Settings = Depends(get_settings)) -> Response:
    """End the session on the server too: every token issued to this user stops working."""
    token = _extract_token(request)
    if token:
        try:
            claims = decode_access_token(settings, token)
        except ApiError:
            claims = None  # expired or forged: nothing to revoke
        if claims is not None:
            async with tenant_session(claims.org_id) as s:
                await s.execute(
                    update(User)
                    .where(User.id == claims.user_id, User.org_id == claims.org_id,
                           User.token_version == claims.version)
                    .values(token_version=User.token_version + 1)
                )
    clear_session_cookie(response)
    response.status_code = 204
    return response


@router.post("/auth/change-password", dependencies=[Depends(auth_rate_limit("password"))])
async def change_password(
    body: ChangePasswordBody,
    request: Request,
    response: Response,
    ctx: Ctx = Depends(current_ctx),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Set a new password and end every other session; the caller receives a fresh one."""
    me_query = select(User).where(User.id == ctx.user_id, User.org_id == ctx.org_id)
    async with ctx.tx() as s:
        user = (await s.execute(me_query)).scalar_one()
        org = await get_org(s, ctx.org_id)
    if org.is_demo_mode:
        raise forbidden("Demo workspaces have no password to change")
    host = client_host(request)
    # A stolen session must not become a way to guess the password.
    await check_account_attempt(user.email, host)
    if not await verify_password_async(body.current_password, user.password_hash):
        raise ApiError(403, "wrong_password", "The current password is incorrect")
    await clear_account_attempts(user.email, host)
    if body.new_password == body.current_password:
        raise ApiError(422, "password_unchanged", "The new password must differ from the current one")
    new_hash = await hash_password_async(body.new_password)
    async with ctx.tx() as s:
        result = cast(
            CursorResult[Any],
            await s.execute(
                update(User)
                .where(User.id == ctx.user_id, User.org_id == ctx.org_id, User.token_version == user.token_version)
                .values(password_hash=new_hash, token_version=User.token_version + 1)
            ),
        )
        if result.rowcount != 1:  # signed out or changed elsewhere while we were hashing
            raise conflict("session_changed", "Your session changed; sign in again and retry")
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="password_changed", target_id=str(ctx.user_id))
    async with ctx.tx() as s:
        user = (await s.execute(me_query)).scalar_one()
    return build_session(settings, user, org, response)


@router.get("/auth/me")
async def me(ctx: Ctx = Depends(current_ctx)) -> dict[str, Any]:
    async with ctx.tx() as s:
        user = (await s.execute(select(User).where(User.id == ctx.user_id, User.org_id == ctx.org_id))).scalar_one()
        org = await get_org(s, ctx.org_id)
    return {"user": user_out(user), "org": org_out(org)}


@router.post("/demo/reset")
async def demo_reset(ctx: Ctx = admin) -> dict[str, Any]:
    async with ctx.tx() as s:
        org = await get_org(s, ctx.org_id)
        if not org.is_demo_mode:
            raise forbidden("Only demo organizations can be reset")
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="demo_reset_requested")
    job_id = await runner.submit("demo_reset", ctx.org_id, ctx.user_id, {}, lock_key=SCAN_LOCK)
    return {"job_id": str(job_id)}



MAX_ACTIVE_API_TOKENS = 20


class ApiTokenBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    days: int = Field(default=90, ge=1, le=365)
    role: str = Field(default="viewer", pattern="^(viewer|engineer)$")


def _require_session(request: Request, settings: Settings) -> None:
    """API tokens can't mint or revoke API tokens: a leaked CI token must not be able to extend itself."""
    token = _extract_token(request)
    if token and decode_access_token(settings, token).kind != "session":
        raise forbidden("Sign in to manage API tokens")


@router.post("/auth/api-tokens")
async def create_api_token(
    body: ApiTokenBody, request: Request, ctx: Ctx = Depends(current_ctx), settings: Settings = Depends(get_settings)
) -> dict[str, Any]:
    from datetime import timedelta

    from app.deps import ROLE_RANK

    _require_session(request, settings)
    if ROLE_RANK.get(body.role, 0) > ROLE_RANK.get(ctx.role, 0):
        raise forbidden(f"You can't create a token above your own role ({ctx.role})")
    from datetime import UTC, datetime

    from app.services.api_tokens import list_tokens

    token, expires = create_access_token(
        settings, user_id=ctx.user_id, org_id=ctx.org_id, role=body.role, ttl=timedelta(days=body.days), kind="api"
    )
    jti = decode_access_token(settings, token).jti
    name = clean_text(body.name)
    # Count and record in one transaction that starts with a write to the user's row (a no-op update):
    # on Postgres that takes the row lock, on SQLite it takes the database write lock up front (the
    # same effect as BEGIN IMMEDIATE). Either way a second request waits here until the first commits,
    # then counts the first one's token, so concurrent requests cannot both pass the cap.
    async with ctx.tx() as s:
        await s.execute(
            update(User).where(User.id == ctx.user_id, User.org_id == ctx.org_id)
            .values(token_version=User.token_version).execution_options(synchronize_session=False)
        )
        now_iso = datetime.now(UTC).isoformat()
        active = [t for t in await list_tokens(s, ctx.org_id, ctx.user_id)
                  if not t["revoked"] and str(t.get("expires_at") or "") > now_iso]
        if len(active) >= MAX_ACTIVE_API_TOKENS:
            raise ApiError(409, "too_many_tokens",
                           f"You already have {MAX_ACTIVE_API_TOKENS} active API tokens; revoke one first")
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="api_token_created", target_id=jti,
                  metadata={"name": name, "role": body.role, "expires_at": expires.isoformat()})
    return {"id": jti, "name": name, "role": body.role, "expires_at": expires.isoformat(), "token": token}


@router.get("/auth/api-tokens")
async def list_api_tokens(ctx: Ctx = Depends(current_ctx)) -> dict[str, Any]:
    from app.services.api_tokens import list_tokens

    async with ctx.tx() as s:
        owner = None if ctx.role == "admin" else ctx.user_id  # admins see every token in the org
        return {"items": await list_tokens(s, ctx.org_id, owner)}


@router.delete("/auth/api-tokens/{token_id}", status_code=204)
async def revoke_api_token(
    token_id: str, request: Request, ctx: Ctx = Depends(current_ctx), settings: Settings = Depends(get_settings)
) -> Response:
    from app.services.api_tokens import list_tokens

    _require_session(request, settings)
    async with ctx.tx() as s:
        owner = None if ctx.role == "admin" else ctx.user_id  # non-admins revoke only their own tokens
        known = {t["id"]: t for t in await list_tokens(s, ctx.org_id, owner)}
        if token_id not in known:
            raise ApiError(404, "not_found", "API token not found")
        if not known[token_id]["revoked"]:
            add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="api_token_revoked", target_id=token_id)
    return Response(status_code=204)
