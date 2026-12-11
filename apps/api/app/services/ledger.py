"""Verified savings ledger: simulate-merge (demo), T+7d / T+30d verification, summaries."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from worker.providers.factory import build_cloud_provider

from app.core.config import get_settings
from app.db.models import (
    AuditLog,
    CloudAccount,
    CloudResource,
    Organization,
    RemediationPR,
    SavingsLedger,
    WasteFinding,
)
from app.db.session import tenant_session
from app.services.common import (
    MERGED_PR_STATES,
    OPEN_PR_STATES,
    add_audit,
    now_utc,
    pr_query,
    to_discovered,
)
from app.services.jobs import JobFailure, JobTracker

logger = logging.getLogger(__name__)

WINDOWS: dict[str, timedelta] = {"T+7d": timedelta(days=7), "T+30d": timedelta(days=30)}
WINDOW_RANK = {"T+7d": 1, "T+30d": 2, "T+90d": 3}


async def applied_changes(session: AsyncSession, org_id: uuid.UUID) -> dict[str, dict[str, Any]]:
    """``{resource_id: {merged_at, projected_monthly_usd, action}}`` reconstructed from merged PRs."""
    rows = (
        await session.execute(
            select(RemediationPR, WasteFinding, CloudResource)
            .join(WasteFinding, WasteFinding.id == RemediationPR.finding_id)
            .join(CloudResource, CloudResource.id == WasteFinding.resource_id)
            .where(RemediationPR.org_id == org_id, RemediationPR.pr_state.in_(MERGED_PR_STATES))
        )
    ).all()
    rows = sorted((r for r in rows if r[0].merged_at is not None), key=lambda r: r[0].merged_at)  # latest wins
    # Demo only: "someone screamed" restarts the instance, so the stop no longer applies.
    restarted = set((
        await session.execute(
            select(AuditLog.target_id).where(AuditLog.org_id == org_id, AuditLog.action == "scream_demo_restarted")
        )
    ).scalars().all())
    return {
        res.resource_id: {
            "merged_at": pr.merged_at,
            "projected_monthly_usd": float(f.projected_monthly_usd),
            "action": dict(f.recommended_action or {}),
            "scream_stop": (pr.branch_name or "").startswith("finops/scream-stop-") and str(pr.id) not in restarted,
        }
        for pr, f, res in rows
    }


async def verify_pr(
    session: AsyncSession,
    org_id: uuid.UUID,
    pr_id: uuid.UUID,
    windows: list[Literal["T+7d", "T+30d"]],
    *,
    simulated: bool,
) -> list[SavingsLedger]:
    """Verify the given windows that are not yet recorded. Ledger rows are append-only."""
    from worker.ledger.cost_verifier import verify_savings

    settings = get_settings()
    row = (
        await session.execute(
            select(RemediationPR, WasteFinding, CloudResource, CloudAccount)
            .join(WasteFinding, WasteFinding.id == RemediationPR.finding_id)
            .join(CloudResource, CloudResource.id == WasteFinding.resource_id)
            .join(CloudAccount, CloudAccount.id == CloudResource.cloud_account_id)
            .where(RemediationPR.org_id == org_id, RemediationPR.id == pr_id)
        )
    ).first()
    if row is None or row[0].merged_at is None:
        raise LookupError("merged pull request not found")
    pr, finding, resource, account = row
    merged_at: datetime = row[0].merged_at
    recorded = set(
        (await session.execute(select(SavingsLedger.verification_window).where(SavingsLedger.pr_id == pr.id)))
        .scalars()
        .all()
    )
    applied = await applied_changes(session, org_id)
    created: list[SavingsLedger] = []
    discovered = to_discovered(resource, account.account_id)
    for window in windows:
        if window in recorded:
            continue
        as_of = merged_at + WINDOWS[window] if simulated else now_utc()
        cloud = build_cloud_provider(account, settings, applied, now=as_of)
        verification = await verify_savings(
            cloud=cloud,
            resource=discovered,
            merged_at=merged_at,
            predicted_monthly_usd=float(finding.monthly_savings_usd),
            window=window,
            as_of=as_of,
            simulated=simulated,
        )
        entry = SavingsLedger(
            org_id=org_id,
            pr_id=pr.id,
            verification_window=verification.verification_window,
            predicted_monthly_usd=round(verification.predicted_monthly_usd, 2),
            verified_monthly_usd=round(verification.verified_monthly_usd, 2),
            variance_pct=round(verification.variance_pct, 2),
            method=verification.method,
            simulated=verification.simulated,
            cost_explorer_proof=verification.proof,
        )
        session.add(entry)
        created.append(entry)
    await session.flush()
    return created


async def simulate_merge(
    session: AsyncSession, org: Organization, pr: RemediationPR, finding: WasteFinding, actor_id: uuid.UUID
) -> list[SavingsLedger]:
    pr.pr_state = "simulated_merged"
    pr.merged_at = now_utc()
    finding.status = "merged"
    add_audit(session, org_id=org.id, actor_user_id=actor_id, action="pr_simulated_merge", target_id=str(pr.id))
    await session.flush()
    entries = await verify_pr(session, org.id, pr.id, ["T+7d", "T+30d"], simulated=True)
    add_audit(session, org_id=org.id, actor_type="system_worker", action="savings_verified",
              target_id=str(pr.id), metadata={"windows": [e.verification_window for e in entries], "simulated": True})
    return entries


async def due_windows(pr: RemediationPR, recorded: set[str], now: datetime) -> list[Literal["T+7d", "T+30d"]]:
    if pr.merged_at is None:
        return []
    due: list[Literal["T+7d", "T+30d"]] = []
    for window, delta in WINDOWS.items():
        if window not in recorded and pr.merged_at + delta <= now:
            due.append(window)  # type: ignore[arg-type]
    return due


async def verify_due_for_org(org_id: uuid.UUID) -> int:
    """Verify every merged (real) PR whose T+7d / T+30d window has elapsed. Returns entries created."""
    created = 0
    async with tenant_session(org_id) as s:
        prs = (
            await s.execute(
                select(RemediationPR).where(RemediationPR.org_id == org_id, RemediationPR.pr_state == "merged")
            )
        ).scalars().all()
        for pr in prs:
            recorded = set(
                (await s.execute(select(SavingsLedger.verification_window).where(SavingsLedger.pr_id == pr.id)))
                .scalars()
                .all()
            )
            windows = await due_windows(pr, recorded, now_utc())
            if not windows:
                continue
            try:
                entries = await verify_pr(s, org_id, pr.id, windows, simulated=False)
            except Exception as exc:
                logger.warning("verification failed for PR %s: %s", pr.id, exc)
                add_audit(s, org_id=org_id, actor_type="system_worker", action="verification_failed",
                          target_id=str(pr.id), metadata={"error": str(exc)[:300]})
                continue
            created += len(entries)
            if entries:
                add_audit(s, org_id=org_id, actor_type="system_worker", action="savings_verified",
                          target_id=str(pr.id), metadata={"windows": [e.verification_window for e in entries]})
    return created


async def run_verification_job(org_id: uuid.UUID, tracker: JobTracker, payload: dict[str, Any]) -> dict[str, Any]:
    await tracker.update("verifying", "running")
    try:
        created = await verify_due_for_org(org_id)
    except Exception as exc:
        raise JobFailure(str(exc)) from exc
    return {"entries_created": created}


# ------------------------------------------------------------------------------------------------
# Summaries
# ------------------------------------------------------------------------------------------------


def latest_per_pr(entries: list[SavingsLedger]) -> dict[uuid.UUID, SavingsLedger]:
    best: dict[uuid.UUID, SavingsLedger] = {}
    for e in entries:
        cur = best.get(e.pr_id)
        if cur is None or WINDOW_RANK.get(e.verification_window, 0) >= WINDOW_RANK.get(cur.verification_window, 0):
            best[e.pr_id] = e
    return best


async def realized_monthly(session: AsyncSession, org_id: uuid.UUID) -> float:
    entries = list(
        (await session.execute(select(SavingsLedger).where(SavingsLedger.org_id == org_id))).scalars().all()
    )
    return round(sum(e.verified_monthly_usd for e in latest_per_pr(entries).values()), 2)


async def summary(session: AsyncSession, org: Organization) -> dict[str, Any]:
    org_id = org.id
    findings = list(
        (await session.execute(select(WasteFinding).where(WasteFinding.org_id == org_id))).scalars().all()
    )
    entries = list(
        (
            await session.execute(
                select(SavingsLedger).where(SavingsLedger.org_id == org_id).order_by(SavingsLedger.verified_at)
            )
        ).scalars().all()
    )
    prs = list((await session.execute(select(RemediationPR).where(RemediationPR.org_id == org_id))).scalars().all())
    fmap = {f.id: f for f in findings}
    identified = sum(
        f.monthly_savings_usd for f in findings if f.status in {"open", "blocked_safety", "pr_created", "merged"}
    )
    pending = sum(
        fmap[p.finding_id].monthly_savings_usd for p in prs if p.pr_state in OPEN_PR_STATES and p.finding_id in fmap
    )
    realized = sum(e.verified_monthly_usd for e in latest_per_pr(entries).values())
    pct = float(org.savings_share_pct or 0.0)

    today = now_utc().date()
    starts = [p.created_at.date() for p in prs] + [e.verified_at.date() for e in entries]
    first = max(min(starts), today - timedelta(days=29)) if starts else today
    trend: list[dict[str, Any]] = []
    day = first
    while day <= today:
        cutoff_entries = [e for e in entries if e.verified_at.date() <= day]
        real_day = sum(e.verified_monthly_usd for e in latest_per_pr(cutoff_entries).values())
        merged_by_day = {e.pr_id for e in cutoff_entries}
        pend_day = sum(
            fmap[p.finding_id].monthly_savings_usd
            for p in prs
            if p.created_at.date() <= day
            and p.finding_id in fmap
            and p.id not in merged_by_day
            and (p.merged_at is None or p.merged_at.date() > day)
        )
        trend.append(
            {
                "date": day.isoformat(),
                "realized_verified_monthly_usd": round(real_day, 2),
                "pending_pr_monthly_usd": round(pend_day, 2),
            }
        )
        day += timedelta(days=1)
    return {
        "identified_monthly_usd": round(identified, 2),
        "pending_pr_monthly_usd": round(pending, 2),
        "realized_verified_monthly_usd": round(realized, 2),
        "realized_verified_annualized_usd": round(realized * 12, 2),
        "savings_share_pct": pct,
        "savings_share_fee_annualized_usd": round(realized * 12 * pct / 100.0, 2),
        "trend": trend,
    }


async def entry_rows(session: AsyncSession, org_id: uuid.UUID) -> list[tuple[SavingsLedger, RemediationPR, WasteFinding, CloudResource]]:
    rows = (
        await session.execute(
            select(SavingsLedger, RemediationPR, WasteFinding, CloudResource)
            .join(RemediationPR, RemediationPR.id == SavingsLedger.pr_id)
            .join(WasteFinding, WasteFinding.id == RemediationPR.finding_id)
            .join(CloudResource, CloudResource.id == WasteFinding.resource_id)
            .where(SavingsLedger.org_id == org_id)
            .order_by(SavingsLedger.verified_at.desc(), SavingsLedger.verification_window)
        )
    ).all()
    return [(r[0], r[1], r[2], r[3]) for r in rows]


__all__ = ["pr_query"]
