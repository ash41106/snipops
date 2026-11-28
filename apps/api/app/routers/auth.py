"""Authentication, demo session and demo reset."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, get_settings
from app.core.errors import ApiError, forbidden
from app.core.rate_limit import auth_rate_limit, check_account_attempt, clear_account_attempts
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
async def login(body: LoginBody, response: Response, settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    check_account_attempt(body.email)
    record = await find_user_by_email(body.email)
    # Exactly one hash verification whether or not the account exists, so timing reveals nothing.
    valid = await verify_password_async(body.password, record.password_hash if record else None)
    if record is None or not valid:
        raise ApiError(401, "invalid_credentials", "Incorrect email or password")
    clear_account_attempts(body.email)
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

