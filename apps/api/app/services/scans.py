"""Scan execution and persistence."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import delete, select
from worker.domain import EvaluatedFinding, ScanConfig, ScanResult, ScanStep
from worker.pipeline import run_scan
from worker.providers.factory import build_cloud_provider, build_vcs_provider

from app.core.config import get_settings
from app.db.models import AuditLog, CloudAccount, CloudResource, GitConnection, RemediationPR, WasteFinding
from app.db.session import tenant_session
from app.services import ledger
from app.services.common import (
    PRESERVED_STATUSES,
    add_audit,
    get_or_create_policy,
    now_utc,
    policy_config,
)
from app.services.jobs import JobFailure, JobTracker

logger = logging.getLogger(__name__)

REPLACEABLE_STATUSES = {"open", "blocked_safety", "ignored_by_policy"}


async def learned_team_rules(s: Any, org_id: uuid.UUID) -> list[dict[str, Any]]:
    """Rules the team taught SnipOps with ``/snipops keep|ignore`` (oldest first)."""
    rows = (
        await s.execute(
            select(AuditLog.meta).where(AuditLog.org_id == org_id, AuditLog.action == "intent_rule_added")
            .order_by(AuditLog.created_at)
        )
    ).scalars().all()
    return [dict(m["rule"]) for m in rows if isinstance(m, dict) and isinstance(m.get("rule"), dict)]


def _finding_fields(ev: EvaluatedFinding) -> dict[str, Any]:
    cand, safety = ev.candidate, ev.safety
    return {
        "finding_type": cand.finding_type.value,
        "workload_class": cand.workload_class.value,
        "current_monthly_usd": round(cand.current_monthly_usd, 2),
        "projected_monthly_usd": round(cand.projected_monthly_usd, 2),
        "monthly_savings_usd": round(cand.monthly_savings_usd, 2),
        "recommended_action": cand.recommended_action.model_dump(mode="json"),
        "safety_score": round(safety.safety_score, 3),
        "safety_breakdown": [b.model_dump(mode="json") for b in safety.breakdown],
        "blast_radius_graph": safety.graph.model_dump(mode="json"),
        "intent_flags": list(safety.intent.flags),
        "intent_explanation": safety.intent.explanation,
        "iac_mapping": ev.iac_mapping.model_dump(mode="json"),
        "candidate": cand.model_dump(mode="json"),
        "runtime": safety.runtime.model_dump(mode="json"),
        "intent": safety.intent.model_dump(mode="json"),
        "safety": safety.model_dump(mode="json"),
        "auto_pr_eligible": safety.auto_pr_eligible,
        "manual_pr_allowed": safety.manual_pr_allowed,
        "patch_preview": None,
        "patch_preview_at": None,
    }


async def persist_scan(
    session: Any, org_id: uuid.UUID, account: CloudAccount, result: ScanResult
) -> dict[str, int]:
    existing_res = {
        r.resource_arn: r
        for r in (
            await session.execute(
                select(CloudResource).where(
                    CloudResource.org_id == org_id, CloudResource.cloud_account_id == account.id
                )
            )
        ).scalars()
    }
    seen_arns: set[str] = set()
    now = now_utc()
    for res in result.resources:
        row = existing_res.get(res.resource_arn)
        if row is None:
            row = CloudResource(
                org_id=org_id,
                cloud_account_id=account.id,
                resource_arn=res.resource_arn,
                resource_id=res.resource_id,
                specs={},
            )
            session.add(row)
            existing_res[res.resource_arn] = row
        seen_arns.add(res.resource_arn)
        summary = result.metrics_summaries.get(res.resource_id)
        row.resource_id = res.resource_id
        row.name = res.name
        row.resource_type = res.resource_type.value
        row.region = res.region
        row.environment = res.environment.value
        row.tags = dict(res.tags)
        row.specs = res.model_dump(mode="json")["specs"]
        row.monthly_cost_usd = round(res.monthly_cost_usd, 2)
        row.metrics_summary = summary.model_dump(mode="json") if summary else None
        row.last_seen_at = now
    await session.flush()
    row_by_rid = {r.resource_id: r for r in existing_res.values()}
    account_resource_ids = {r.id for r in existing_res.values()}

    existing_f = {
        f.finding_key: f
        for f in (await session.execute(select(WasteFinding).where(WasteFinding.org_id == org_id))).scalars()
    }
    with_pr = set(
        (await session.execute(select(RemediationPR.finding_id).where(RemediationPR.org_id == org_id)))
        .scalars()
        .all()
    )
    seen_keys: set[str] = set()
    created = updated = 0
    for ev in result.findings:
        key = ev.candidate.key
        resource_row = row_by_rid.get(ev.candidate.resource_id)
        if resource_row is None:
            continue
        seen_keys.add(key)
        row = existing_f.get(key)
        fields = _finding_fields(ev)
        if row is None:
            session.add(
                WasteFinding(
                    org_id=org_id,
                    resource_id=resource_row.id,
                    finding_key=key,
                    status=ev.safety.status.value,
                    **fields,
                )
            )
            created += 1
            continue
        if row.status in PRESERVED_STATUSES:
            continue
        for attr, value in fields.items():
            setattr(row, attr, value)
        row.resource_id = resource_row.id
        if row.status != "dismissed":
            row.status = ev.safety.status.value
        updated += 1

    removed = 0
    for key, row in existing_f.items():
        if (
            key not in seen_keys
            and row.resource_id in account_resource_ids
            and row.status in REPLACEABLE_STATUSES
            and row.id not in with_pr
        ):
            await session.delete(row)
            removed += 1
    await session.flush()

    remaining = set(
        (await session.execute(select(WasteFinding.resource_id).where(WasteFinding.org_id == org_id)))
        .scalars()
        .all()
    )
    stale = [r.id for arn, r in existing_res.items() if arn not in seen_arns and r.id not in remaining]
    if stale:
        await session.execute(delete(CloudResource).where(CloudResource.id.in_(stale)))
    return {"created": created, "updated": updated, "removed": removed, "resources": len(result.resources)}


async def run_scan_job(org_id: uuid.UUID, tracker: JobTracker, payload: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    account_filter = payload.get("cloud_account_id")
    async with tenant_session(org_id) as s:
        query = select(CloudAccount).where(CloudAccount.org_id == org_id)
        if account_filter:
            query = query.where(CloudAccount.id == uuid.UUID(account_filter))
        accounts = list((await s.execute(query)).scalars().all())
        if not accounts:
            raise JobFailure("No connected cloud account to scan")
        git = (
            await s.execute(
                select(GitConnection).where(GitConnection.org_id == org_id).order_by(GitConnection.created_at)
            )
        ).scalars().first()
        policy = policy_config(await get_or_create_policy(s, org_id))
        team_rules = await learned_team_rules(s, org_id)
        applied = await ledger.applied_changes(s, org_id)
        for acc in accounts:
            acc.status = "scanning"
        add_audit(s, org_id=org_id, action="scan_started", actor_type="system_worker",
                  metadata={"accounts": [str(a.id) for a in accounts]})

    async def progress(step: ScanStep, status: str, detail: dict[str, Any]) -> None:
        await tracker.update(step, status, detail)

    summary: dict[str, Any] = {"findings": 0, "resources": 0, "warnings": [], "accounts": 0}
    total_spend = tracked = 0.0
    try:
        for acc in accounts:
            now = now_utc()
            cloud = build_cloud_provider(acc, settings, applied, now=now)
            vcs = build_vcs_provider(git, settings) if git else None
            config = ScanConfig(
                account_id=acc.account_id,
                regions=list(acc.regions or ["us-east-1"]),
                now=now,
                tf_state_bucket=acc.tf_state_bucket,
                tf_state_prefix=acc.tf_state_prefix or "",
                repo_full_name=git.repo_full_name if git else None,
                default_branch=git.default_branch if git else "main",
                root_dir=git.root_dir or "." if git else ".",
                workspace_root=settings.sandbox_root,
                policy=policy,
                llm_enabled=bool(settings.anthropic_api_key),
                is_demo=acc.provider == "demo_aws",
                team_rules=team_rules,
            )
            result = await run_scan(cloud=cloud, vcs=vcs, config=config, progress=progress)
            async with tenant_session(org_id) as s:
                fresh = (
                    await s.execute(select(CloudAccount).where(CloudAccount.id == acc.id, CloudAccount.org_id == org_id))
                ).scalar_one()
                counts = await persist_scan(s, org_id, fresh, result)
                fresh.last_scanned_at = result.finished_at
                fresh.status = "connected"
                fresh.last_error = None
                fresh.spend_summary = {
                    "total_monthly_spend_usd": result.total_monthly_spend_usd,
                    "tracked_monthly_spend_usd": result.tracked_monthly_spend_usd,
                }
                add_audit(s, org_id=org_id, action="scan_completed", actor_type="system_worker",
                          target_id=str(acc.id), metadata={**counts, "warnings": len(result.warnings)})
            total_spend += result.total_monthly_spend_usd
            tracked += result.tracked_monthly_spend_usd
            summary["findings"] += len(result.findings)
            summary["resources"] += len(result.resources)
            summary["warnings"].extend(result.warnings[:20])
            summary["accounts"] += 1
    except Exception as exc:
        async with tenant_session(org_id) as s:
            for acc in accounts:
                row = (
                    await s.execute(select(CloudAccount).where(CloudAccount.id == acc.id, CloudAccount.org_id == org_id))
                ).scalar_one_or_none()
                if row is not None:
                    row.status = "error"
                    row.last_error = str(exc)[:1000]
            add_audit(s, org_id=org_id, action="scan_failed", actor_type="system_worker", metadata={"error": str(exc)[:500]})
        raise
    summary["total_monthly_spend_usd"] = round(total_spend, 2)
    summary["tracked_monthly_spend_usd"] = round(tracked, 2)
    return summary
