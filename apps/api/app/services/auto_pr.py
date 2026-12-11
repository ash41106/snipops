"""Auto-PR: open pull requests, without a click, for findings the organization policy marks eligible.

Demo organizations are skipped so that visitors walk through the manual flow themselves.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from worker.safety.policy import find_protected_tag

from app.core.config import get_settings
from app.db.models import CloudResource, GitConnection, RemediationPR, WasteFinding
from app.db.session import tenant_session
from app.services.common import add_audit, finding_query, get_or_create_policy, get_org, patch_signature
from app.services.jobs import JobBusy, remediation_lock, runner
from app.services.remediation import HELD_STATES, needs_override

logger = logging.getLogger(__name__)


async def _candidates(org_id: uuid.UUID, limit: int) -> list[tuple[uuid.UUID, str]]:
    async with tenant_session(org_id) as s:
        if (await get_org(s, org_id)).is_demo_mode:
            return []
        git = (await s.execute(select(GitConnection.id).where(GitConnection.org_id == org_id))).scalars().first()
        if git is None:
            return []
        policy = await get_or_create_policy(s, org_id)
        # A finding that ever had a PR is left alone: closing one must not make SnipOps reopen it.
        had_pr = set(
            (await s.execute(select(RemediationPR.finding_id).where(RemediationPR.org_id == org_id))).scalars()
        )
        everything = (await s.execute(finding_query(org_id))).all()
        # The same goes for every finding sharing a patch with one that had a PR (count / for_each instances),
        # and a shared patch is left alone when it would also change a finding someone held back.
        taken: set[str] = set()
        held: set[str] = set()
        for f, _, _ in everything:
            sig = patch_signature(f.iac_mapping)
            if sig is None:
                continue
            if f.id in had_pr:
                taken.add(sig)
            if f.status in HELD_STATES:
                held.add(sig)
        rows = (
            await s.execute(
                finding_query(org_id)
                .where(WasteFinding.status == "open", WasteFinding.auto_pr_eligible.is_(True))
                .order_by(WasteFinding.monthly_savings_usd.desc(), CloudResource.resource_id)
            )
        ).all()
        chosen: list[tuple[uuid.UUID, str]] = []
        for finding, resource, _ in rows:
            mapping = finding.iac_mapping or {}
            sig = patch_signature(mapping)
            if (
                finding.id in had_pr
                or (sig is not None and (sig in taken or sig in held))
                or not finding.manual_pr_allowed
                or mapping.get("mode") != "terraform"
                or not mapping.get("patch_plan")
                or finding.finding_type not in (policy.auto_pr_enabled_types or [])
                or finding.safety_score < policy.min_safety_score_auto_pr
                or (resource.environment == "prod" and policy.prod_requires_manual_approval)
                or find_protected_tag(resource.tags or {}, policy.protected_tags or {})
                or needs_override(finding, policy.min_safety_score_manual_pr)
            ):
                continue
            chosen.append((finding.id, finding.finding_key))
            if sig is not None:
                taken.add(sig)  # one pull request per shared patch
            if len(chosen) >= limit:
                break
    return chosen


async def open_auto_prs(org_id: uuid.UUID) -> list[uuid.UUID]:
    """Queue a remediation job per eligible finding (capped per scan). Returns the job ids."""
    jobs: list[uuid.UUID] = []
    for finding_id, finding_key in await _candidates(org_id, get_settings().auto_pr_max_per_scan):
        try:
            job_id = await runner.submit(
                "remediation", org_id, None, {"finding_id": str(finding_id), "user_id": None},
                lock_key=remediation_lock(finding_id),
            )
        except JobBusy:
            continue
        async with tenant_session(org_id) as s:
            add_audit(
                s, org_id=org_id, actor_type="system_worker", action="auto_pr_requested",
                target_id=str(finding_id), metadata={"finding_key": finding_key, "job_id": str(job_id)},
            )
        jobs.append(job_id)
    return jobs
