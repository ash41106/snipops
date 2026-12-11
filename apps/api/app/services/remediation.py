"""Remediation: request validation (safety gate / RBAC) and the PR-generation job."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from worker.providers.factory import build_vcs_provider
from worker.safety.policy import find_protected_tag

from app.core.config import get_settings
from app.core.errors import ApiError, conflict, forbidden, not_found
from app.db.models import CloudAccount, CloudResource, GitConnection, RemediationPR, User, WasteFinding
from app.db.session import tenant_session
from app.services.common import (
    add_audit,
    finding_query,
    get_or_create_policy,
    now_utc,
    shared_patch_findings,
    to_discovered,
    to_evaluated,
)
from app.services.jobs import JobFailure, JobTracker
from app.services.notifications import notify_slack

logger = logging.getLogger(__name__)


COVERED_STATES = {"pr_created", "merged"}
HELD_STATES = {"blocked_safety", "dismissed", "ignored_by_policy"}


def shared_conflict(siblings: list[tuple[WasteFinding, CloudResource]]) -> tuple[str, str] | None:
    """Why a patch shared with other findings cannot go ahead: ``(code, message)``, or None."""
    covered = [r.name or r.resource_id for f, r in siblings if f.status in COVERED_STATES]
    if covered:
        return (
            "covered_by_pr",
            f"A pull request for {covered[0]} already makes this change: the same line sets every instance.",
        )
    held = [f"{r.name or r.resource_id} ({f.status})" for f, r in siblings if f.status in HELD_STATES]
    if held:
        return (
            "shared_with_held",
            "This change also applies to " + ", ".join(held) + ", which must not be changed. "
            "Split the shared block in code first.",
        )
    return None


def needs_override(finding: WasteFinding, manual_threshold: float) -> bool:
    """Blocked by the scan (policy or a blocking check), or below the organization's current threshold."""
    return finding.status == "blocked_safety" or round(finding.safety_score * 1000) < round(manual_threshold * 1000)


def broken_references(finding: WasteFinding) -> str | None:
    """Why no override can help: the teardown leaves other Terraform pointing at the resource."""
    for item in finding.safety_breakdown or []:
        if item.get("check") == "downstream_tf_refs" and item.get("blocking"):
            return str(item.get("detail") or "Other Terraform still references this resource.")
    return None


async def authorize_remediation(
    session: AsyncSession,
    *,
    org_id: uuid.UUID,
    finding_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str,
    override_safety: bool,
    override_reason: str | None,
) -> WasteFinding:
    row = (await session.execute(finding_query(org_id).where(WasteFinding.id == finding_id))).first()
    if row is None:
        raise not_found("finding")
    finding: WasteFinding = row[0]
    if finding.status in {"pr_created", "merged"}:
        raise conflict("already_remediated", "A pull request already exists for this finding")
    if finding.status in {"dismissed", "ignored_by_policy"}:
        raise conflict("not_remediable", f"Finding is {finding.status}; it cannot be remediated")
    resource: CloudResource = row[1]
    blocked = shared_conflict(await shared_patch_findings(session, org_id, finding))
    if blocked:
        raise conflict(*blocked)
    policy = await get_or_create_policy(session, org_id)
    # Tags protected after the last scan apply immediately, without waiting for a rescan.
    if find_protected_tag(resource.tags or {}, policy.protected_tags or {}):
        raise conflict("protected_resource", "This resource carries a protected tag")
    action = finding.recommended_action or {}
    if not action.get("automatable", True) or not finding.manual_pr_allowed:
        raise conflict(
            "not_automatable",
            "This finding is advisory / runbook-only. Use the generated Verified Ops Runbook instead of a PR.",
        )
    mapping = finding.iac_mapping or {}
    if mapping.get("mode") != "terraform" or not mapping.get("patch_plan"):
        raise conflict(
            "no_patch_plan",
            "This resource has no Terraform patch plan (unmanaged / ClickOps); use the Verified Ops Runbook.",
        )
    broken = broken_references(finding)
    if broken:
        raise conflict(
            "breaks_terraform",
            f"{broken} Remove or update those references first; an override cannot make this patch valid.",
        )
    if needs_override(finding, policy.min_safety_score_manual_pr):
        if role != "admin":
            raise forbidden("Only an admin can override a safety block")
        if not override_safety:
            raise conflict(
                "safety_blocked",
                f"Blocked by the safety gate (score {finding.safety_score:.3f}, manual-PR threshold "
                f"{policy.min_safety_score_manual_pr:.2f}); an admin override is required",
            )
        if not (override_reason or "").strip():
            raise ApiError(422, "override_reason_required", "A reason is required to override the safety gate")
        add_audit(
            session,
            org_id=org_id,
            actor_user_id=user_id,
            action="safety_override",
            target_id=str(finding.id),
            metadata={"safety_score": finding.safety_score, "reason": override_reason, "finding_key": finding.finding_key},
        )
    return finding


SCREAM_BLOCKING_STATUSES = {"blocked_safety", "ignored_by_policy", "dismissed"}


async def scream_guard(
    session: AsyncSession, org_id: uuid.UUID, finding: WasteFinding, resource: CloudResource
) -> tuple[str, str] | None:
    """The remediation checks a scream test must pass at every stage (``authorize_remediation`` without the
    status / existing-PR checks): finding status, protected tags, safety gate, references and team rules."""
    from datetime import UTC, datetime

    from worker.safety.team_rules import matching_rule

    from app.services.scans import learned_team_rules

    if finding.status in SCREAM_BLOCKING_STATUSES:
        return "not_remediable", f"the finding is {finding.status}"
    policy = await get_or_create_policy(session, org_id)
    if find_protected_tag(resource.tags or {}, policy.protected_tags or {}):
        return "protected_resource", "the resource carries a protected tag"
    if needs_override(finding, policy.min_safety_score_manual_pr):
        return "safety_blocked", (
            f"the safety gate blocks it (score {finding.safety_score:.3f}, manual-PR threshold "
            f"{policy.min_safety_score_manual_pr:.2f})"
        )
    broken = broken_references(finding)
    if broken:
        return "breaks_terraform", broken
    mapping = finding.iac_mapping or {}
    rule = matching_rule(
        await learned_team_rules(session, org_id), datetime.now(UTC), resource_id=resource.resource_id,
        tf_address=mapping.get("tf_address"), name=resource.name, finding_type=finding.finding_type,
        tags=resource.tags,
    )
    if rule is not None:
        return "team_rule", f"a team rule says {rule.get('verb')}: {rule.get('reason')}"
    return None


def _validation_logs(validation: dict[str, Any] | None) -> str:
    lines: list[str] = []
    for step in (validation or {}).get("steps", []):
        lines.append(f"[{step.get('status')}] {step.get('name')} ({step.get('runner')}, {step.get('duration_ms', 0)} ms)")
        if step.get("output"):
            lines.append(str(step["output"]).rstrip())
    return "\n".join(lines)


def _scream_args(scream: dict[str, Any] | None) -> dict[str, Any] | None:
    if not scream:
        return None
    from datetime import datetime

    stopped = scream.get("stopped_at")
    return {**scream, "stopped_at": datetime.fromisoformat(stopped) if isinstance(stopped, str) else None}


async def run_remediation_job(org_id: uuid.UUID, tracker: JobTracker, payload: dict[str, Any]) -> dict[str, Any]:
    from worker.remediation import RemediationNotAllowedError, RemediationValidationError, remediate_finding

    settings = get_settings()
    finding_id = uuid.UUID(payload["finding_id"])
    user_id = uuid.UUID(payload["user_id"]) if payload.get("user_id") else None
    await tracker.update("preparing", "running")
    async with tenant_session(org_id) as s:
        row = (
            await s.execute(
                finding_query(org_id).add_columns(CloudAccount).where(WasteFinding.id == finding_id)
                .where(CloudAccount.id == CloudResource.cloud_account_id)
            )
        ).first()
        if row is None:
            raise JobFailure("finding not found")
        finding, resource, aws_account_id, _account = row
        # Checked again under the job lock: the finding may have changed since the request was accepted.
        scream = payload.get("scream") or None
        finishing = bool(scream and scream.get("stage") == "finish")
        live = ["open", "simulated_open"] if finishing else ["open", "simulated_open", "merged", "simulated_merged"]
        existing = (
            await s.execute(
                select(RemediationPR.id).where(
                    RemediationPR.org_id == org_id, RemediationPR.finding_id == finding_id,
                    RemediationPR.pr_state.in_(live),
                )
            )
        ).scalars().first()
        allowed = {"merged"} if finishing else {"open", "blocked_safety"}  # finish: after the stop PR merged
        if existing is not None or finding.status not in allowed:
            raise JobFailure(f"finding is {finding.status}; no pull request was opened")
        siblings = await shared_patch_findings(s, org_id, finding)
        blocked = shared_conflict(siblings)
        if blocked:
            raise JobFailure(blocked[1])
        if finishing:
            guard = await scream_guard(s, org_id, finding, resource)
            if guard:
                raise JobFailure(f"Scream test cannot delete: {guard[1]}")
        sibling_ids = [f.id for f, _ in siblings]
        shared = [
            {"resource_id": r.resource_id, "name": r.name, "monthly_savings_usd": float(f.monthly_savings_usd)}
            for f, r in siblings
        ]
        git = (
            await s.execute(
                select(GitConnection).where(GitConnection.org_id == org_id).order_by(GitConnection.created_at)
            )
        ).scalars().first()
        if git is None:
            raise JobFailure("No git repository is connected for this organization")
        user = (
            await s.execute(select(User).where(User.id == user_id, User.org_id == org_id))
        ).scalar_one_or_none() if user_id else None
        evaluated = to_evaluated(finding)
        discovered = to_discovered(resource, aws_account_id)
        meta = {"finding_key": finding.finding_key, "savings": finding.monthly_savings_usd}
        email = user.email if user else None
        repo, base_branch = git.repo_full_name, git.default_branch
        vcs = build_vcs_provider(git, settings)
    await tracker.update("preparing", "completed")

    await tracker.update("remediating", "running")
    try:
        result = await remediate_finding(
            vcs=vcs,
            resource=discovered,
            finding=evaluated,
            repo_full_name=repo,
            base_branch=base_branch,
            now=now_utc(),
            actor_email=email,
            shared_with=shared,
            scream=_scream_args(scream),
        )
    except RemediationValidationError as exc:
        report = getattr(exc, "report", None)
        diagnostics = (
            report.model_dump(mode="json")
            if report is not None and hasattr(report, "model_dump")
            else {"message": str(exc)}
        )
        raise JobFailure(f"Patch validation failed: {exc}", {"validation": diagnostics}) from exc
    except RemediationNotAllowedError as exc:
        raise JobFailure(f"Remediation not allowed: {exc}") from exc
    await tracker.update("remediating", "completed", {"branch": result.branch_name})

    await tracker.update("saving", "running")
    validation = result.validation.model_dump(mode="json")
    async with tenant_session(org_id) as s:
        pr = RemediationPR(
            org_id=org_id,
            finding_id=finding_id,
            repo_full_name=repo,
            pr_number=result.pr_number,
            pr_url=result.pr_url,
            branch_name=result.branch_name,
            title=result.pr_title,
            body_markdown=result.pr_body_markdown,
            hcl_diff=result.unified_diff,
            rollback_script=result.rollback_script,
            files_changed=list(result.files_changed),
            commit_sha=result.commit_sha,
            validation=validation,
            validation_passed=bool(result.validation.passed),
            validation_logs=_validation_logs(validation),
            pr_state=result.pr_state,
            created_by=user_id,
        )
        s.add(pr)
        db_finding = (
            await s.execute(select(WasteFinding).where(WasteFinding.id == finding_id, WasteFinding.org_id == org_id))
        ).scalar_one()
        db_finding.status = "pr_created"
        # The same line sets every sibling instance: this one pull request covers them all.
        for sib in (
            await s.execute(
                select(WasteFinding).where(
                    WasteFinding.org_id == org_id, WasteFinding.id.in_(sibling_ids), WasteFinding.status == "open"
                )
            )
        ).scalars():
            sib.status = "pr_created"
        add_audit(
            s, org_id=org_id, actor_user_id=user_id, action="pr_created", target_id=str(pr.id),
            metadata={**meta, "pr_number": result.pr_number, "repo": repo, "state": result.pr_state,
                      "also_covers": [x["resource_id"] for x in shared]},
        )
        if scream:
            await s.flush()
            add_audit(
                s, org_id=org_id, actor_user_id=user_id,
                action="scream_test_started" if scream.get("stage") == "stop" else "scream_test_finished",
                target_id=str(pr.id), metadata={"finding_id": str(finding_id), "wait_days": scream.get("wait_days")},
            )
        pr_id = pr.id
    await tracker.update("saving", "completed")
    await notify_slack(
        org_id,
        f"SnipOps opened PR #{result.pr_number} on {repo}: {result.pr_title} "
        f"(saves ${meta['savings']:,.2f}/mo)",
    )
    return {"pr_id": str(pr_id)}
