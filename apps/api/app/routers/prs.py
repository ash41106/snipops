"""Remediation pull requests, rollback scripts and the demo simulate-merge flow."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import Response
from sqlalchemy import func, select, update

from app.core.errors import conflict, forbidden, not_found
from app.db.models import RemediationPR, SavingsLedger
from app.deps import Ctx, engineer, viewer
from app.services import ledger
from app.services.common import OPEN_PR_STATES, get_org, pr_query
from app.services.notifications import notify_slack
from app.services.serializers import ledger_entry, pr_summary

router = APIRouter(tags=["prs"])


def _pr_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise not_found("pull request") from exc


@router.get("/prs")
async def list_prs(
    state: str | None = None,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0, le=1_000_000_000),
    ctx: Ctx = viewer,
) -> dict[str, Any]:
    query = pr_query(ctx.org_id)
    if state:
        query = query.where(RemediationPR.pr_state.in_([v.strip() for v in state.split(",") if v.strip()]))
    async with ctx.tx() as s:
        total = (await s.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
        rows = (
            await s.execute(query.order_by(RemediationPR.created_at.desc(), RemediationPR.id).limit(limit).offset(offset))
        ).all()
    return {"items": [pr_summary(*r) for r in rows], "total": int(total)}


async def _load(ctx: Ctx, s: Any, pr_id: uuid.UUID) -> Any:
    row = (await s.execute(pr_query(ctx.org_id).where(RemediationPR.id == pr_id))).first()
    if row is None:
        raise not_found("pull request")
    return row


async def _ledger_for(s: Any, ctx: Ctx, pr_id: uuid.UUID) -> list[dict[str, Any]]:
    return [ledger_entry(*r) for r in await ledger.entry_rows(s, ctx.org_id) if r[0].pr_id == pr_id]


@router.get("/prs/{pr_id}")
async def get_pr(pr_id: str, ctx: Ctx = viewer) -> dict[str, Any]:
    pid = _pr_id(pr_id)
    async with ctx.tx() as s:
        pr, finding, resource, email = await _load(ctx, s, pid)
        entries = await _ledger_for(s, ctx, pid)
    out = pr_summary(pr, finding, resource, email)
    out.update(
        {
            "body_markdown": pr.body_markdown,
            "hcl_diff": pr.hcl_diff,
            "rollback_script": pr.rollback_script,
            "validation": pr.validation,
            "validation_logs": pr.validation_logs,
            "files_changed": list(pr.files_changed or []),
            "commit_sha": pr.commit_sha,
            "ledger": entries,
        }
    )
    return out


@router.get("/prs/{pr_id}/rollback.sh")
async def rollback_script(pr_id: str, ctx: Ctx = viewer) -> Response:
    pid = _pr_id(pr_id)
    async with ctx.tx() as s:
        pr, _, resource, _ = await _load(ctx, s, pid)
    safe_id = "".join(c if c.isalnum() or c in "-_." else "_" for c in resource.resource_id)
    return Response(
        pr.rollback_script,
        media_type="text/x-shellscript",
        headers={"Content-Disposition": f'attachment; filename="rollback_{safe_id}.sh"'},
    )


@router.post("/prs/{pr_id}/simulate-merge")
async def simulate_merge(pr_id: str, ctx: Ctx = engineer) -> dict[str, Any]:
    pid = _pr_id(pr_id)
    async with ctx.tx() as s:
        org = await get_org(s, ctx.org_id)
        if not org.is_demo_mode:
            raise forbidden("Simulated merges are only available in demo organizations")
        # Claim the PR in one statement: of several concurrent requests exactly one gets the row.
        claimed = await s.execute(
            update(RemediationPR)
            .where(
                RemediationPR.id == pid, RemediationPR.org_id == ctx.org_id,
                RemediationPR.pr_state.in_(OPEN_PR_STATES),
            )
            .values(pr_state="simulated_merged")
            .execution_options(synchronize_session=False)
        )
        pr, finding, resource, email = await _load(ctx, s, pid)
        if claimed.rowcount != 1:  # type: ignore[attr-defined]
            raise conflict("pr_not_open", f"Pull request is {pr.pr_state}; only open PRs can be merged")
        await ledger.simulate_merge(s, org, pr, finding, ctx.user_id)
        entries = await _ledger_for(s, ctx, pid)
        summary = pr_summary(pr, finding, resource, email)
        verified = sum(
            e.verified_monthly_usd
            for e in (await s.execute(select(SavingsLedger).where(SavingsLedger.pr_id == pid))).scalars()
            if e.verification_window == "T+30d"
        )
    await notify_slack(
        ctx.org_id,
        f"SnipOps verified ${verified:,.2f}/mo savings for PR #{pr.pr_number} ({resource.name or resource.resource_id})",
    )
    return {"pr": summary, "ledger": entries}
