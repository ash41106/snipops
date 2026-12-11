"""Dashboard summary and the verified savings ledger."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import Response
from sqlalchemy import func, select

from app.db.models import CloudAccount, CloudResource, Job, RemediationPR
from app.deps import Ctx, viewer
from app.services import ledger
from app.services.common import add_audit, finding_query, get_org
from app.services.serializers import finding_summary, job_out, ledger_entry, money

router = APIRouter(tags=["analytics"])

CATEGORY = {
    "ebs_volume": "EBS",
    "ec2_instance": "EC2",
    "rds_instance": "RDS",
    "nat_gateway": "NAT",
    "eip": "EIP",
    "ebs_snapshot": "Snapshots",
    "log_group": "Logs",
}
STATUSES = ["open", "pr_created", "merged", "dismissed", "blocked_safety", "ignored_by_policy"]
LIVE_STATUSES = {"open", "blocked_safety", "pr_created"}


@router.get("/dashboard/summary")
async def dashboard_summary(ctx: Ctx = viewer) -> dict[str, Any]:
    async with ctx.tx() as s:
        rows = (await s.execute(finding_query(ctx.org_id))).all()
        pr_finding_ids = set(
            (await s.execute(select(RemediationPR.finding_id).where(RemediationPR.org_id == ctx.org_id))).scalars().all()
        )
        accounts = list(
            (await s.execute(select(CloudAccount).where(CloudAccount.org_id == ctx.org_id))).scalars().all()
        )
        resources_count = (
            await s.execute(select(func.count(CloudResource.id)).where(CloudResource.org_id == ctx.org_id))
        ).scalar_one()
        last_scan = (
            await s.execute(
                select(Job)
                .where(Job.org_id == ctx.org_id, Job.kind.in_(["scan", "demo_reset"]))
                .order_by(Job.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        realized = await ledger.realized_monthly(s, ctx.org_id)

    by_status = dict.fromkeys(STATUSES, 0)
    cat: dict[str, dict[str, float]] = {}
    env: dict[str, dict[str, float]] = {}
    identified = pending = 0.0
    quick: list[tuple[float, dict[str, Any]]] = []
    for f, r, acct in rows:
        by_status[f.status] = by_status.get(f.status, 0) + 1
        if f.status in LIVE_STATUSES:
            identified += f.monthly_savings_usd
            for bucket, key in ((cat, CATEGORY.get(r.resource_type, r.resource_type)), (env, r.environment or "unknown")):
                entry = bucket.setdefault(key, {"monthly_savings_usd": 0.0, "count": 0})
                entry["monthly_savings_usd"] += f.monthly_savings_usd
                entry["count"] += 1
        if f.status == "pr_created":
            pending += f.monthly_savings_usd
        if f.status == "open" and f.manual_pr_allowed and f.safety_score >= 0.85 and f.monthly_savings_usd > 0:
            quick.append((f.monthly_savings_usd, finding_summary(f, r, acct, f.id in pr_finding_ids)))
    quick.sort(key=lambda t: t[0], reverse=True)
    total_spend = sum(float((a.spend_summary or {}).get("total_monthly_spend_usd", 0.0)) for a in accounts)
    tracked = sum(float((a.spend_summary or {}).get("tracked_monthly_spend_usd", 0.0)) for a in accounts)
    return {
        "monthly_cloud_spend_usd": money(total_spend),
        "tracked_monthly_spend_usd": money(tracked),
        "identified_waste_monthly_usd": money(identified),
        "pending_pr_savings_monthly_usd": money(pending),
        "realized_verified_savings_monthly_usd": money(realized),
        "realized_verified_savings_annualized_usd": money(realized * 12),
        "resources_count": resources_count,
        "findings_count": len(rows),
        "findings_by_status": by_status,
        "by_category": [
            {"category": k, "monthly_savings_usd": money(v["monthly_savings_usd"]), "count": int(v["count"])}
            for k, v in sorted(cat.items(), key=lambda kv: -kv[1]["monthly_savings_usd"])
        ],
        "by_environment": [
            {"environment": k, "monthly_savings_usd": money(v["monthly_savings_usd"]), "count": int(v["count"])}
            for k, v in sorted(env.items(), key=lambda kv: -kv[1]["monthly_savings_usd"])
        ],
        "quick_wins": [q[1] for q in quick[:5]],
        "last_scan": job_out(last_scan) if last_scan else None,
    }


@router.get("/ledger/summary")
async def ledger_summary(ctx: Ctx = viewer) -> dict[str, Any]:
    async with ctx.tx() as s:
        return await ledger.summary(s, await get_org(s, ctx.org_id))


@router.get("/ledger/entries")
async def ledger_entries(limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0, le=1_000_000_000), ctx: Ctx = viewer) -> dict[str, Any]:
    async with ctx.tx() as s:
        rows = await ledger.entry_rows(s, ctx.org_id)
    items = [ledger_entry(*r) for r in rows]
    return {"items": items[offset : offset + limit], "total": len(items)}


def _spreadsheet_safe(value: Any) -> Any:
    """Stop a resource name such as ``=HYPERLINK(...)`` being run as a formula by a spreadsheet."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


@router.get("/ledger/export")
async def ledger_export(format: str = Query("csv", pattern="^(csv|json)$"), ctx: Ctx = viewer) -> Response:
    async with ctx.tx() as s:
        rows = await ledger.entry_rows(s, ctx.org_id)
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="ledger_exported", metadata={"format": format})
    items = [ledger_entry(*r) for r in rows]
    if format == "json":
        return Response(
            json.dumps({"items": items, "total": len(items)}, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="snipops_ledger.json"'},
        )
    buf = io.StringIO()
    columns = [
        "id", "pr_number", "resource_id", "resource_name", "finding_type", "verification_window",
        "predicted_monthly_usd", "verified_monthly_usd", "variance_pct", "method", "simulated", "verified_at",
    ]
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    writer.writerows([{k: _spreadsheet_safe(v) for k, v in item.items()} for item in items])
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="snipops_ledger.csv"'},
    )

