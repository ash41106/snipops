"""Findings: list / detail / telemetry / dismiss / remediate."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import Float, cast, func, or_, select

from app.core.config import get_settings
from app.core.errors import conflict, forbidden, not_found
from app.db.models import CloudAccount, CloudResource, GitConnection, RemediationPR, User, WasteFinding
from app.db.session import tenant_session
from app.deps import Ctx, engineer, viewer
from app.services import ledger
from app.services.common import (
    add_audit,
    finding_query,
    get_or_create_policy,
    get_org,
    now_utc,
    to_discovered,
    to_evaluated,
)
from app.services.jobs import job_is_active, remediation_lock, runner
from app.services.remediation import authorize_remediation, broken_references, needs_override
from app.services.serializers import finding_summary, pr_summary
from app.services.validation import clean_text

logger = logging.getLogger(__name__)
router = APIRouter(tags=["findings"])

PREVIEW_TIMEOUT_S = 45.0
SORT_COLUMNS = {
    "savings": WasteFinding.monthly_savings_usd,
    "safety": WasteFinding.safety_score,
    "created": WasteFinding.created_at,
}


MAX_OFFSET = 1_000_000_000


class DismissBody(BaseModel):
    reason: str = Field(max_length=2000)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        return clean_text(value, multiline=True)


class RemediateBody(BaseModel):
    override_safety: bool = False
    override_reason: str | None = Field(default=None, max_length=2000)


def _uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise not_found(what) from exc


@router.get("/findings")
async def list_findings(
    status: str | None = None,
    finding_type: str | None = None,
    environment: str | None = None,
    resource_type: str | None = None,
    min_savings: float | None = Query(None, ge=0),
    min_safety_score: float | None = Query(None, ge=0, le=1),
    q: str | None = Query(None, max_length=200),
    sort: Literal["savings", "safety", "created"] = "savings",
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0, le=MAX_OFFSET),
    ctx: Ctx = viewer,
) -> dict[str, Any]:
    query = finding_query(ctx.org_id)
    for field, raw in (
        (WasteFinding.status, status),
        (WasteFinding.finding_type, finding_type),
        (CloudResource.environment, environment),
        (CloudResource.resource_type, resource_type),
    ):
        if raw:
            values = [v.strip() for v in raw.split(",") if v.strip()]
            query = query.where(field.in_(values))
    if min_savings is not None:
        query = query.where(cast(WasteFinding.monthly_savings_usd, Float) >= min_savings)
    if min_safety_score is not None:
        query = query.where(cast(WasteFinding.safety_score, Float) >= min_safety_score)
    if q and (term := q.replace("\x00", "").strip().lower()):
        # "%" and "_" typed by the user are literal characters, not wildcards.
        term = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = f"%{term}%"
        query = query.where(
            or_(
                func.lower(CloudResource.name).like(like, escape="\\"),
                func.lower(CloudResource.resource_id).like(like, escape="\\"),
                func.lower(WasteFinding.finding_type).like(like, escape="\\"),
            )
        )
    column = SORT_COLUMNS[sort]
    query = query.order_by(column.desc() if order == "desc" else column.asc(), WasteFinding.id)
    async with ctx.tx() as s:
        total = (await s.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
        rows = (await s.execute(query.limit(limit).offset(offset))).all()
        ids = [r[0].id for r in rows]
        with_pr = set(
            (
                await s.execute(
                    select(RemediationPR.finding_id).where(
                        RemediationPR.org_id == ctx.org_id, RemediationPR.finding_id.in_(ids)
                    )
                )
            ).scalars()
        ) if ids else set()
    return {"items": [finding_summary(f, r, a, f.id in with_pr) for f, r, a in rows], "total": int(total)}


async def _load(ctx: Ctx, s: Any, finding_id: uuid.UUID) -> tuple[WasteFinding, CloudResource, str]:
    row = (await s.execute(finding_query(ctx.org_id).where(WasteFinding.id == finding_id))).first()
    if row is None:
        raise not_found("finding")
    return row[0], row[1], row[2]


async def _compute_preview(ctx: Ctx, finding: WasteFinding) -> dict[str, Any] | None:
    """Dry-run the patch plan once and cache it on the finding."""
    from worker.domain import IacMapping
    from worker.providers.factory import build_vcs_provider
    from worker.remediation import preview_patch

    mapping = IacMapping.model_validate(finding.iac_mapping or {"mode": "clickops"})
    if mapping.mode != "terraform" or not mapping.patch_plan:
        return None
    async with ctx.tx() as s:
        git = (
            await s.execute(
                select(GitConnection).where(GitConnection.org_id == ctx.org_id).order_by(GitConnection.created_at)
            )
        ).scalars().first()
    if git is None:
        return None
    try:
        vcs = build_vcs_provider(git, get_settings())
        preview = await asyncio.wait_for(
            preview_patch(vcs=vcs, mapping=mapping, repo_full_name=git.repo_full_name, base_branch=git.default_branch),
            timeout=PREVIEW_TIMEOUT_S,
        )
    except (TimeoutError, ValueError, RuntimeError, OSError) as exc:
        logger.warning("patch preview failed for finding %s: %s", finding.id, type(exc).__name__)
        return {"success": False, "unified_diff": "", "files_changed": [], "lines_changed": 0,
                "orphaned_references": [], "error": f"preview unavailable: {exc}"}
    payload = preview.model_dump(mode="json")
    async with ctx.tx() as s:
        row = (
            await s.execute(select(WasteFinding).where(WasteFinding.id == finding.id, WasteFinding.org_id == ctx.org_id))
        ).scalar_one_or_none()
        if row is not None:
            row.patch_preview = payload
            row.patch_preview_at = now_utc()
    return payload


def _rollback_preview(finding: WasteFinding, resource: CloudResource, account_id: str) -> str | None:
    from worker.remediation.rollback_gen import generate_rollback_script

    try:
        return generate_rollback_script(
            finding=to_evaluated(finding), resource=to_discovered(resource, account_id), commit_sha=None
        )
    except (ValueError, KeyError, TypeError) as exc:
        logger.info("rollback preview unavailable for %s: %s", finding.id, exc)
        return None


@router.get("/findings/{finding_id}")
async def get_finding(finding_id: str, ctx: Ctx = viewer) -> dict[str, Any]:
    fid = _uuid(finding_id, "finding")
    async with ctx.tx() as s:
        finding, resource, account_id = await _load(ctx, s, fid)
        pr_row = (
            await s.execute(
                select(RemediationPR, User.email)
                .outerjoin(User, User.id == RemediationPR.created_by)
                .where(RemediationPR.org_id == ctx.org_id, RemediationPR.finding_id == fid)
                .order_by(RemediationPR.created_at.desc())
            )
        ).first()
        policy = await get_or_create_policy(s, ctx.org_id)
        threshold = float(policy.min_safety_score_manual_pr)
    preview = finding.patch_preview
    if preview is None and pr_row is None and finding.status not in {"dismissed", "ignored_by_policy"}:
        preview = await _compute_preview(ctx, finding)
    candidate = finding.candidate or {}
    mapping = finding.iac_mapping or {}
    out = finding_summary(finding, resource, account_id, pr_row is not None)
    out["resource"].update(
        {
            "tags": resource.tags or {},
            "specs": resource.specs or {},
            "monthly_cost_usd": round(float(resource.monthly_cost_usd or 0.0), 2),
            "metrics_summary": _summary_without_series(resource.metrics_summary),
        }
    )
    out.update(
        {
            "evidence": candidate.get("evidence", {}),
            "rightsizing": candidate.get("rightsizing"),
            "analysis": candidate.get("analysis"),
            "safety_breakdown": finding.safety_breakdown or [],
            "blast_radius_graph": finding.blast_radius_graph or {"nodes": [], "edges": []},
            "runtime": finding.runtime,
            "intent": finding.intent,
            "intent_explanation": finding.intent_explanation,
            "iac_mapping": mapping,
            "patch_preview": preview,
            "runbook_sh": mapping.get("runbook_sh"),
            "rollback_preview": pr_row[0].rollback_script if pr_row else _rollback_preview(finding, resource, account_id),
            "pr": pr_summary(pr_row[0], finding, resource, pr_row[1]) if pr_row else None,
            "dismissed_reason": finding.dismissed_reason,
            "requires_override": needs_override(finding, threshold),
            "override_blocked_reason": broken_references(finding),
        }
    )
    return out


def _summary_without_series(summary: dict[str, Any] | None) -> dict[str, Any] | None:
    if summary is None:
        return None
    return {k: v for k, v in summary.items() if k != "timeseries_preview"}


UNITS = {
    "CPUUtilization": "percent",
    "mem_used_percent": "percent",
    "FreeableMemory": "bytes",
    "NetworkIn": "bytes",
    "NetworkOut": "bytes",
    "BytesOutToDestination": "bytes",
    "BytesInFromSource": "bytes",
    "ActiveConnectionCount": "count",
    "DatabaseConnections": "count",
    "ReadIOPS": "ops",
    "WriteIOPS": "ops",
    "VolumeReadOps": "ops",
    "VolumeWriteOps": "ops",
}


async def _hourly_series(
    account: CloudAccount, resource: CloudResource, window_days: float
) -> list[dict[str, Any]] | None:
    """Full-resolution series straight from the provider; ``None`` if the provider is unavailable."""
    from worker.providers.factory import build_cloud_provider
    from worker.telemetry import fetch_resource_metrics

    settings = get_settings()
    end = (resource.last_seen_at or now_utc()).replace(minute=0, second=0, microsecond=0)
    try:
        async with tenant_session(account.org_id) as s:
            applied = await ledger.applied_changes(s, account.org_id)
        cloud = build_cloud_provider(account, settings, applied, now=end)
        series = await fetch_resource_metrics(
            cloud, to_discovered(resource, account.account_id), start=end - timedelta(days=window_days), end=end
        )
    except (ImportError, ValueError, RuntimeError, OSError) as exc:
        logger.info("hourly telemetry unavailable for %s: %s", resource.resource_id, type(exc).__name__)
        return None
    return [
        {
            "metric": name,
            "unit": s.unit,
            "points": [[ts.isoformat(), round(float(v), 4)] for ts, v in zip(s.timestamps, s.values, strict=False)],
        }
        for name, s in series.items()
    ]


@router.get("/findings/{finding_id}/telemetry")
async def finding_telemetry(
    finding_id: str, resolution: Literal["1h", "6h"] = "6h", ctx: Ctx = viewer
) -> dict[str, Any]:
    fid = _uuid(finding_id, "finding")
    async with ctx.tx() as s:
        finding, resource, _ = await _load(ctx, s, fid)
        account = (
            await s.execute(
                select(CloudAccount).where(
                    CloudAccount.id == resource.cloud_account_id, CloudAccount.org_id == ctx.org_id
                )
            )
        ).scalar_one()
    summary = resource.metrics_summary or {}
    window_days = float(summary.get("window_days") or 90.0)
    series: list[dict[str, Any]] | None = None
    served = resolution
    if resolution == "1h":
        series = await _hourly_series(account, resource, window_days)
    if series is None:
        served = "6h"
        series = [
            {"metric": name, "unit": UNITS.get(name, "count"), "points": points}
            for name, points in (summary.get("timeseries_preview") or {}).items()
        ]
    stats: dict[str, Any] = dict(summary.get("metrics") or {})
    analysis = (finding.candidate or {}).get("analysis") or {}
    for name, value in (analysis.get("stats") or {}).items():
        stats.setdefault(name, value)
    changepoints = summary.get("changepoints") or analysis.get("changepoints")

    reference_lines: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    for metric, st in stats.items():
        if not isinstance(st, dict):
            continue
        for key, label in (("p50", "P50"), ("p999", "P99.9")):
            if st.get(key) is not None:
                reference_lines.append({"metric": metric, "label": label, "value": round(float(st[key]), 4)})
        for ts in st.get("spike_timestamps") or []:
            markers.append({"ts": ts, "label": f"{metric} spike", "kind": "spike"})
    for cp in (changepoints or {}).get("changepoints") or []:
        rel = float(cp.get("relative_change") or 0.0)
        markers.append({"ts": cp.get("timestamp"), "label": f"Changepoint ({rel * 100:+.0f}%)", "kind": "changepoint"})
    markers.sort(key=lambda m: str(m["ts"]))
    return {
        "resource_id": resource.resource_id,
        "window_days": window_days,
        "resolution": served,
        "series": series,
        "stats": stats,
        "changepoints": changepoints,
        "reference_lines": reference_lines,
        "markers": markers,
    }


@router.post("/findings/{finding_id}/dismiss")
async def dismiss_finding(finding_id: str, body: DismissBody, ctx: Ctx = engineer) -> dict[str, Any]:
    fid = _uuid(finding_id, "finding")
    async with ctx.tx() as s:
        await _load(ctx, s, fid)  # 404 for other tenants before revealing anything about jobs
    if await job_is_active(ctx.org_id, remediation_lock(fid)):
        raise conflict("remediation_in_progress", "A pull request is being prepared for this finding")
    async with ctx.tx() as s:
        finding, resource, account_id = await _load(ctx, s, fid)
        open_pr = (
            await s.execute(
                select(RemediationPR.id).where(
                    RemediationPR.org_id == ctx.org_id, RemediationPR.finding_id == fid,
                    RemediationPR.pr_state.in_(["open", "simulated_open", "merged", "simulated_merged"]),
                )
            )
        ).scalars().first()
        if finding.status in {"pr_created", "merged"} or open_pr is not None:
            raise conflict("has_pull_request", "A pull request exists for this finding; close it instead")
        finding.status = "dismissed"
        finding.dismissed_reason = body.reason
        finding.updated_at = now_utc()
        add_audit(
            s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="finding_dismissed", target_id=str(fid),
            metadata={"reason": finding.dismissed_reason, "finding_key": finding.finding_key},
        )
        await s.flush()
    return finding_summary(finding, resource, account_id, False)


@router.post("/findings/{finding_id}/remediate")
async def remediate(finding_id: str, body: RemediateBody | None = None, ctx: Ctx = engineer) -> dict[str, Any]:
    fid = _uuid(finding_id, "finding")
    body = body or RemediateBody()
    async with ctx.tx() as s:
        finding = await authorize_remediation(
            s,
            org_id=ctx.org_id,
            finding_id=fid,
            user_id=ctx.user_id,
            role=ctx.role,
            override_safety=body.override_safety,
            override_reason=body.override_reason,
        )
        running = (
            await s.execute(
                select(func.count()).select_from(RemediationPR).where(
                    RemediationPR.org_id == ctx.org_id, RemediationPR.finding_id == fid,
                    RemediationPR.pr_state.in_(["open", "simulated_open"]),
                )
            )
        ).scalar_one()
        if running:
            raise conflict("already_remediated", "A pull request already exists for this finding")
        add_audit(
            s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="remediation_requested", target_id=str(fid),
            metadata={"override_safety": body.override_safety, "finding_key": finding.finding_key},
        )
    job_id = await runner.submit(
        "remediation", ctx.org_id, ctx.user_id,
        {"finding_id": str(fid), "user_id": str(ctx.user_id), "override_safety": body.override_safety},
        lock_key=remediation_lock(fid),
    )
    return {"job_id": str(job_id)}



class ScreamBody(BaseModel):
    wait_days: int = Field(default=14, ge=3, le=60)


async def _scream_rows(s: Any, ctx: Ctx, fid: uuid.UUID) -> tuple[WasteFinding, CloudResource]:
    row = (await s.execute(finding_query(ctx.org_id).where(WasteFinding.id == fid))).first()
    if row is None:
        raise not_found("finding")
    return row[0], row[1]


@router.get("/findings/{finding_id}/scream-test")
async def scream_test_status(finding_id: str, ctx: Ctx = viewer) -> dict[str, Any]:
    from app.services.scream import scream_state

    fid = _uuid(finding_id, "finding")
    async with ctx.tx() as s:
        finding, resource = await _scream_rows(s, ctx, fid)
        out = await scream_state(s, ctx.org_id, finding, resource, now_utc())
        out["demo"] = bool((await get_org(s, ctx.org_id)).is_demo_mode)
        return out


@router.post("/findings/{finding_id}/scream-test/demo-scream")
async def scream_test_demo_scream(finding_id: str, ctx: Ctx = engineer) -> dict[str, Any]:
    """Demo only: pretend someone needed the instance and started it again (shows the "screamed" path)."""
    from app.services.scream import scream_state

    fid = _uuid(finding_id, "finding")
    async with ctx.tx() as s:
        if not (await get_org(s, ctx.org_id)).is_demo_mode:
            raise forbidden("Only demo organizations can simulate a scream")
        finding, resource = await _scream_rows(s, ctx, fid)
        state = await scream_state(s, ctx.org_id, finding, resource, now_utc())
        if state["stage"] not in ("waiting", "awaiting_scan", "ready"):
            raise conflict("scream_not_stopped", f"Scream test is {state['stage']}; nothing is stopped")
        resource.specs = {**(resource.specs or {}), "state": "running"}
        resource.last_seen_at = now_utc()
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="scream_demo_restarted",
                  target_id=state["stop_pr_id"], metadata={"finding_id": str(fid)})
        out = await scream_state(s, ctx.org_id, finding, resource, now_utc())
        out["demo"] = True
        return out


@router.post("/findings/{finding_id}/scream-test")
async def scream_test_start(finding_id: str, body: ScreamBody | None = None, ctx: Ctx = engineer) -> dict[str, Any]:
    """Stage 1: open a PR that only stops the instance."""
    from app.services.scream import scream_state

    fid = _uuid(finding_id, "finding")
    body = body or ScreamBody()
    async with ctx.tx() as s:
        finding, resource = await _scream_rows(s, ctx, fid)
        state = await scream_state(s, ctx.org_id, finding, resource, now_utc())
        if not state["supported"]:
            raise conflict("scream_unsupported", f"Scream test not available: {state['reason']}")
        if state["stage"] != "available":
            raise conflict("scream_in_progress", f"A scream test is already {state['stage']}")
        await authorize_remediation(s, org_id=ctx.org_id, finding_id=fid, user_id=ctx.user_id, role=ctx.role,
                                    override_safety=False, override_reason=None)
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="scream_test_requested",
                  target_id=str(fid), metadata={"wait_days": body.wait_days})
    job_id = await runner.submit(
        "remediation", ctx.org_id, ctx.user_id,
        {"finding_id": str(fid), "user_id": str(ctx.user_id), "override_safety": False,
         "scream": {"stage": "stop", "wait_days": body.wait_days}},
        lock_key=remediation_lock(fid),
    )
    return {"job_id": str(job_id)}


@router.post("/findings/{finding_id}/scream-test/finish")
async def scream_test_finish(finding_id: str, ctx: Ctx = engineer) -> dict[str, Any]:
    """Stage 3: nobody screamed during the wait, open the delete PR."""
    from app.services.remediation import scream_guard
    from app.services.scream import scream_state

    fid = _uuid(finding_id, "finding")
    async with ctx.tx() as s:
        finding, resource = await _scream_rows(s, ctx, fid)
        state = await scream_state(s, ctx.org_id, finding, resource, now_utc())
        guard = await scream_guard(s, ctx.org_id, finding, resource)
        if guard:
            raise conflict(guard[0], f"Scream test cannot delete: {guard[1]}")
        if state["stage"] != "ready":
            raise conflict("scream_not_ready", f"Scream test is {state['stage']}, not ready to delete")
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="scream_test_finish_requested",
                  target_id=str(fid), metadata={"stop_pr_id": state["stop_pr_id"]})
    job_id = await runner.submit(
        "remediation", ctx.org_id, ctx.user_id,
        {"finding_id": str(fid), "user_id": str(ctx.user_id), "override_safety": False,
         "scream": {"stage": "finish", "wait_days": state["wait_days"], "stopped_at": state["stopped_at"],
                    # demo merges never touch the repo, so only then may the stop block be absent
                    "simulated": state.get("stop_pr_state") == "simulated_merged"}},
        lock_key=remediation_lock(fid),
    )
    return {"job_id": str(job_id)}
