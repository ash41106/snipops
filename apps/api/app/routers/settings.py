"""Org policies and the immutable audit log."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import func, select

from app.core.crypto import get_crypto
from app.core.errors import ApiError
from app.db.models import AuditLog, User
from app.deps import Ctx, admin, viewer
from app.services.common import add_audit, get_or_create_policy, now_utc
from app.services.notifications import is_slack_webhook
from app.services.serializers import iso, policy_out

router = APIRouter(tags=["settings"])

TagKey = Annotated[str, StringConstraints(max_length=128)]
TagValue = Annotated[str, StringConstraints(max_length=256)]


class PolicyBody(BaseModel):
    min_monthly_savings_usd: float = Field(ge=0, le=1_000_000)
    min_safety_score_auto_pr: float = Field(ge=0, le=1)
    min_safety_score_manual_pr: float = Field(ge=0, le=1)
    auto_pr_enabled_types: list[str] = Field(default_factory=list, max_length=32)
    protected_tags: dict[TagKey, TagValue] = Field(default_factory=dict, max_length=50)
    prod_requires_manual_approval: bool = True
    slack_webhook_url: str | None = Field(default=None, max_length=500)
    clear_slack_webhook: bool = False

    @field_validator("slack_webhook_url")
    @classmethod
    def _https(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not is_slack_webhook(value):
            raise ValueError("Slack webhook URL must look like https://hooks.slack.com/services/...")
        return value

    @field_validator("auto_pr_enabled_types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        from worker.domain import FindingType

        allowed = {t.value for t in FindingType}
        bad = [v for v in value if v not in allowed]
        if bad:
            raise ValueError(f"unknown finding types: {', '.join(bad)}")
        return sorted(set(value))


@router.get("/policies")
async def get_policy(ctx: Ctx = viewer) -> dict[str, Any]:
    async with ctx.tx() as s:
        return policy_out(await get_or_create_policy(s, ctx.org_id))


@router.put("/policies")
async def put_policy(body: PolicyBody, ctx: Ctx = admin) -> dict[str, Any]:
    if body.min_safety_score_auto_pr < body.min_safety_score_manual_pr:
        raise ApiError(422, "invalid_policy", "Auto-PR threshold must be >= the manual-PR threshold")
    async with ctx.tx() as s:
        policy = await get_or_create_policy(s, ctx.org_id)
        before = policy_out(policy)
        policy.min_monthly_savings_usd = body.min_monthly_savings_usd
        policy.min_safety_score_auto_pr = body.min_safety_score_auto_pr
        policy.min_safety_score_manual_pr = body.min_safety_score_manual_pr
        policy.auto_pr_enabled_types = body.auto_pr_enabled_types
        policy.protected_tags = {k.strip(): v.strip() for k, v in body.protected_tags.items() if k.strip()}
        policy.prod_requires_manual_approval = body.prod_requires_manual_approval
        if body.slack_webhook_url:
            policy.slack_webhook_url_encrypted = get_crypto().encrypt(
                body.slack_webhook_url, aad=str(ctx.org_id).encode()
            )
        elif body.clear_slack_webhook:
            policy.slack_webhook_url_encrypted = None
        policy.updated_at = now_utc()
        await s.flush()
        after = policy_out(policy)
        add_audit(
            s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="policy_updated", target_id=str(policy.id),
            metadata={"before": before, "after": after},
        )
    return after


@router.get("/audit-logs")
async def audit_logs(
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0, le=1_000_000_000),
    action: str | None = None,
    ctx: Ctx = viewer,
) -> dict[str, Any]:
    query = (
        select(AuditLog, User.email)
        .outerjoin(User, User.id == AuditLog.actor_user_id)
        .where(AuditLog.org_id == ctx.org_id)
    )
    if action:
        query = query.where(AuditLog.action.in_([a.strip() for a in action.split(",") if a.strip()]))
    async with ctx.tx() as s:
        total = (await s.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
        rows = (
            await s.execute(query.order_by(AuditLog.created_at.desc(), AuditLog.id).limit(limit).offset(offset))
        ).all()
    return {
        "items": [
            {
                "id": str(log.id),
                "actor_type": log.actor_type,
                "actor_email": email,
                "action": log.action,
                "target_id": log.target_id,
                "metadata": log.meta or {},
                "created_at": iso(log.created_at),
            }
            for log, email in rows
        ],
        "total": int(total),
    }
