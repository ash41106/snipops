"""Scream-test state, derived from the PRs and audit log (no extra tables)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from worker.remediation import scream as st

from app.db.models import AuditLog, CloudResource, RemediationPR, WasteFinding

MERGED = {"merged", "simulated_merged"}
OPEN = {"open", "simulated_open"}


def _stage_of(pr: RemediationPR) -> str | None:
    name = pr.branch_name or ""
    for stage in ("stop", "finish"):
        if name.startswith(f"{st.BRANCH_PREFIX}{stage}-"):
            return stage
    return None


async def scream_state(s: Any, org_id: Any, finding: WasteFinding, resource: CloudResource, now: datetime) -> dict[str, Any]:
    from app.services.remediation import scream_guard

    reason = st.unsupported_reason_raw(finding.finding_type, finding.iac_mapping)
    guard = await scream_guard(s, org_id, finding, resource)
    prs = (
        await s.execute(
            select(RemediationPR).where(RemediationPR.org_id == org_id, RemediationPR.finding_id == finding.id)
            .order_by(RemediationPR.created_at)
        )
    ).scalars().all()
    stop = next((p for p in reversed(prs) if _stage_of(p) == "stop" and p.pr_state != "closed"), None)
    finish = next((p for p in reversed(prs) if _stage_of(p) == "finish" and p.pr_state != "closed"), None)
    if stop is None and reason is None and guard is not None:
        reason = guard[1]  # start-time check: a new scream test cannot begin
    out: dict[str, Any] = {"supported": reason is None, "reason": reason, "stage": "available" if reason is None else "unavailable",
                           "wait_days": st.DEFAULT_WAIT_DAYS, "stop_pr_id": None, "finish_pr_id": None,
                           "stopped_at": None, "ends_at": None, "guard_warning": None}
    if stop is None:
        return out
    if guard is not None and finish is None:
        # The test is already running: keep showing it, but say the delete is off and how to back out.
        out["guard_warning"] = (f"The delete is blocked: {guard[1]}. Revert the stop PR (or close it if it is "
                                "still open) to bring the instance back.")
    meta = (
        await s.execute(
            select(AuditLog.meta).where(AuditLog.org_id == org_id, AuditLog.action == "scream_test_started",
                                        AuditLog.target_id == str(stop.id))
        )
    ).scalars().first() or {}
    wait = int(meta.get("wait_days") or st.DEFAULT_WAIT_DAYS)
    out.update(wait_days=wait, stop_pr_id=str(stop.id), stop_pr_state=stop.pr_state)
    if finish is not None:
        out.update(finish_pr_id=str(finish.id), stage="finished" if finish.pr_state in MERGED else "deleting")
        return out
    if stop.pr_state in OPEN:
        out["stage"] = "stopping"
        return out
    if stop.pr_state not in MERGED or stop.merged_at is None:
        return out
    # Demo sandbox: simulated time cannot pass, so the wait is skipped (the next demo scan decides).
    ends = stop.merged_at + timedelta(days=0 if stop.pr_state == "simulated_merged" else wait)
    out.update(stopped_at=stop.merged_at.isoformat(), ends_at=ends.isoformat())
    seen = resource.last_seen_at
    state = (resource.specs or {}).get("state")
    if seen is not None and seen > stop.merged_at and state == "running":
        out["stage"] = "screamed"  # someone started it again: never offer the delete
    elif now < ends:
        out["stage"] = "waiting"
    elif seen is not None and seen >= ends and state == "stopped":
        out["stage"] = "ready" if guard is None else "blocked"
    else:
        out["stage"] = "awaiting_scan"  # the wait is over; a scan must confirm it is still stopped
    return out
