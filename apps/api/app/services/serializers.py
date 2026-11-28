"""ORM row -> API payload mappers (field names follow docs/CONTRACTS.md section 4)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.db.models import (
    CloudAccount,
    CloudResource,
    GitConnection,
    Job,
    Organization,
    OrgPolicy,
    RemediationPR,
    SavingsLedger,
    User,
    WasteFinding,
)


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def money(value: float | None) -> float:
    return round(float(value or 0.0), 2)


def user_out(u: User) -> dict[str, Any]:
    return {"id": str(u.id), "email": u.email, "full_name": u.full_name, "role": u.role}


def org_out(o: Organization) -> dict[str, Any]:
    return {
        "id": str(o.id),
        "name": o.name,
        "slug": o.slug,
        "is_demo_mode": bool(o.is_demo_mode),
        "billing_plan": o.billing_plan,
        "savings_share_pct": float(o.savings_share_pct or 0.0),
    }


def resource_ref(r: CloudResource, aws_account_id: str) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "resource_id": r.resource_id,
        "resource_arn": r.resource_arn,
        "resource_type": r.resource_type,
        "name": r.name,
        "region": r.region,
        "environment": r.environment,
        "account_id": aws_account_id,
    }


def finding_summary(f: WasteFinding, r: CloudResource, aws_account_id: str, has_pr: bool) -> dict[str, Any]:
    mapping = f.iac_mapping or {}
    return {
        "id": str(f.id),
        "finding_type": f.finding_type,
        "workload_class": f.workload_class,
        "status": f.status,
        "resource": resource_ref(r, aws_account_id),
        "current_monthly_usd": money(f.current_monthly_usd),
        "projected_monthly_usd": money(f.projected_monthly_usd),
        "monthly_savings_usd": money(f.monthly_savings_usd),
        "annual_savings_usd": money(f.monthly_savings_usd * 12),
        "safety_score": float(f.safety_score),
        "auto_pr_eligible": bool(f.auto_pr_eligible),
        "manual_pr_allowed": bool(f.manual_pr_allowed),
        "iac": {
            "mode": mapping.get("mode"),
            "tier": mapping.get("tier"),
            "resolver": mapping.get("resolver"),
            "file_path": mapping.get("file_path"),
            "line_start": mapping.get("line_start"),
        },
        "recommended_action": f.recommended_action,
        "intent_flags": list(f.intent_flags or []),
        "has_pr": has_pr,
        "created_at": iso(f.created_at),
        "updated_at": iso(f.updated_at),
    }


def pr_summary(pr: RemediationPR, f: WasteFinding, r: CloudResource, creator_email: str | None) -> dict[str, Any]:
    return {
        "id": str(pr.id),
        "finding_id": str(pr.finding_id),
        "title": pr.title,
        "repo_full_name": pr.repo_full_name,
        "pr_number": pr.pr_number,
        "pr_url": pr.pr_url,
        "branch_name": pr.branch_name,
        "pr_state": pr.pr_state,
        "validation_passed": bool(pr.validation_passed),
        "monthly_savings_usd": money(f.monthly_savings_usd),
        "resource_name": r.name or r.resource_id,
        "resource_id": r.resource_id,
        "finding_type": f.finding_type,
        "merged_at": iso(pr.merged_at),
        "created_at": iso(pr.created_at),
        "created_by_email": creator_email,
    }


def ledger_entry(e: SavingsLedger, pr: RemediationPR, f: WasteFinding, r: CloudResource) -> dict[str, Any]:
    return {
        "id": str(e.id),
        "pr_id": str(e.pr_id),
        "pr_number": pr.pr_number,
        "resource_id": r.resource_id,
        "resource_name": r.name or r.resource_id,
        "finding_type": f.finding_type,
        "verification_window": e.verification_window,
        "predicted_monthly_usd": money(e.predicted_monthly_usd),
        "verified_monthly_usd": money(e.verified_monthly_usd),
        "variance_pct": float(e.variance_pct or 0.0),
        "method": e.method,
        "simulated": bool(e.simulated),
        "cost_explorer_proof": e.cost_explorer_proof,
        "verified_at": iso(e.verified_at),
    }


def job_out(j: Job) -> dict[str, Any]:
    return {
        "id": str(j.id),
        "kind": j.kind,
        "status": j.status,
        "current_step": j.current_step,
        "progress_pct": j.progress_pct,
        "steps": j.steps or [],
        "result": j.result,
        "error": j.error,
        "created_at": iso(j.created_at),
        "started_at": iso(j.started_at),
        "finished_at": iso(j.finished_at),
    }


def policy_out(p: OrgPolicy) -> dict[str, Any]:
    return {
        "min_monthly_savings_usd": money(p.min_monthly_savings_usd),
        "min_safety_score_auto_pr": float(p.min_safety_score_auto_pr),
        "min_safety_score_manual_pr": float(p.min_safety_score_manual_pr),
        "auto_pr_enabled_types": list(p.auto_pr_enabled_types or []),
        "protected_tags": dict(p.protected_tags or {}),
        "prod_requires_manual_approval": bool(p.prod_requires_manual_approval),
        "slack_webhook_configured": bool(p.slack_webhook_url_encrypted),
        "updated_at": iso(p.updated_at),
    }


def cloud_account_out(a: CloudAccount) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "provider": a.provider,
        "display_name": a.display_name,
        "account_id": a.account_id,
        "role_arn": a.role_arn,
        "regions": list(a.regions or []),
        "tf_state_bucket": a.tf_state_bucket,
        "tf_state_prefix": a.tf_state_prefix or "",
        "status": a.status,
        "last_error": a.last_error,
        "last_scanned_at": iso(a.last_scanned_at),
        "created_at": iso(a.created_at),
    }


def git_connection_out(g: GitConnection) -> dict[str, Any]:
    return {
        "id": str(g.id),
        "provider": g.provider,
        "installation_id": g.installation_id,
        "repo_full_name": g.repo_full_name,
        "default_branch": g.default_branch,
        "iac_tool": g.iac_tool,
        "root_dir": g.root_dir,
        "created_at": iso(g.created_at),
    }
