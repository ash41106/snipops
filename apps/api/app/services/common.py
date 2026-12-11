"""Shared helpers: audit log, row <-> engine-model conversion, policy access, common queries."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from worker.domain import (
    CandidateFinding,
    DiscoveredResource,
    Environment,
    EvaluatedFinding,
    IacMapping,
    PolicyConfig,
    ResourceType,
    SafetyEvaluation,
)

from app.db.models import (
    AuditLog,
    CloudAccount,
    CloudResource,
    Organization,
    OrgPolicy,
    RemediationPR,
    User,
    WasteFinding,
)

PRESERVED_STATUSES = {"pr_created", "merged"}
OPEN_PR_STATES = {"open", "simulated_open"}
MERGED_PR_STATES = {"merged", "simulated_merged"}


def now_utc() -> datetime:
    return datetime.now(UTC)


def add_audit(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    action: str,
    actor_user_id: uuid.UUID | None = None,
    actor_type: str = "user",
    target_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            org_id=org_id,
            actor_user_id=actor_user_id,
            actor_type=actor_type,
            action=action,
            target_id=target_id,
            meta=metadata or {},
        )
    )


async def get_org(session: AsyncSession, org_id: uuid.UUID) -> Organization:
    org = (await session.execute(select(Organization).where(Organization.id == org_id))).scalar_one_or_none()
    if org is None:
        raise LookupError("organization not found")
    return org


async def get_or_create_policy(session: AsyncSession, org_id: uuid.UUID) -> OrgPolicy:
    policy = (await session.execute(select(OrgPolicy).where(OrgPolicy.org_id == org_id))).scalar_one_or_none()
    if policy is None:
        policy = OrgPolicy(org_id=org_id)
        session.add(policy)
        await session.flush()
    return policy


def policy_config(policy: OrgPolicy | None) -> PolicyConfig:
    if policy is None:
        return PolicyConfig()
    return PolicyConfig(
        min_monthly_savings_usd=float(policy.min_monthly_savings_usd),
        min_safety_score_auto_pr=float(policy.min_safety_score_auto_pr),
        min_safety_score_manual_pr=float(policy.min_safety_score_manual_pr),
        auto_pr_enabled_types=list(policy.auto_pr_enabled_types or []),
        protected_tags=dict(policy.protected_tags or {}),
        prod_requires_manual_approval=bool(policy.prod_requires_manual_approval),
    )


def to_discovered(row: CloudResource, aws_account_id: str) -> DiscoveredResource:
    return DiscoveredResource(
        resource_id=row.resource_id,
        resource_arn=row.resource_arn,
        resource_type=ResourceType(row.resource_type),
        region=row.region,
        account_id=aws_account_id,
        name=row.name,
        environment=Environment(row.environment or "unknown"),
        tags={str(k): str(v) for k, v in (row.tags or {}).items()},
        specs=dict(row.specs or {}),
        monthly_cost_usd=float(row.monthly_cost_usd or 0.0),
    )


def to_evaluated(f: WasteFinding) -> EvaluatedFinding:
    if not (f.candidate and f.iac_mapping and f.safety):
        raise ValueError("finding has no stored engine payload; re-run a scan")
    return EvaluatedFinding(
        candidate=CandidateFinding.model_validate(f.candidate),
        iac_mapping=IacMapping.model_validate(f.iac_mapping),
        safety=SafetyEvaluation.model_validate(f.safety),
    )


def finding_query(org_id: uuid.UUID) -> Select[WasteFinding, CloudResource, str]:
    """``(WasteFinding, CloudResource, aws_account_id)`` rows for one tenant."""
    return (
        select(WasteFinding, CloudResource, CloudAccount.account_id)
        .join(CloudResource, CloudResource.id == WasteFinding.resource_id)
        .join(CloudAccount, CloudAccount.id == CloudResource.cloud_account_id)
        .where(WasteFinding.org_id == org_id, CloudResource.org_id == org_id)
    )


def pr_query(org_id: uuid.UUID) -> Select[RemediationPR, WasteFinding, CloudResource, str | None]:
    """``(RemediationPR, WasteFinding, CloudResource, creator_email)`` rows for one tenant."""
    return (
        select(RemediationPR, WasteFinding, CloudResource, User.email)
        .join(WasteFinding, WasteFinding.id == RemediationPR.finding_id)
        .join(CloudResource, CloudResource.id == WasteFinding.resource_id)
        .outerjoin(User, User.id == RemediationPR.created_by)
        .where(RemediationPR.org_id == org_id, WasteFinding.org_id == org_id)
    )


def patch_signature(mapping: dict[str, Any] | None) -> str | None:
    """Identity of the code change a finding needs: findings that share it edit the same lines.

    Resources made by ``count`` / ``for_each`` (or by one module called in a loop) share a block, so a
    patch to that block changes every instance: one pull request must cover them all.
    """
    if not mapping or mapping.get("mode") != "terraform" or not mapping.get("patch_plan"):
        return None
    ops = sorted(json.dumps(op, sort_keys=True, default=str) for op in mapping["patch_plan"])
    return json.dumps([mapping.get("repo"), ops])


async def shared_patch_findings(
    session: AsyncSession, org_id: uuid.UUID, finding: WasteFinding
) -> list[tuple[WasteFinding, CloudResource]]:
    """Other findings of the organization whose patch is the same change as ``finding``'s."""
    sig = patch_signature(finding.iac_mapping)
    if sig is None:
        return []
    rows = (
        await session.execute(
            finding_query(org_id).where(
                WasteFinding.id != finding.id,
                WasteFinding.finding_type == finding.finding_type,
            )
        )
    ).all()
    return [(f, r) for f, r, _ in rows if patch_signature(f.iac_mapping) == sig]
