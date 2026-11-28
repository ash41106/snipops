"""Background jobs and scan triggering."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import select

from app.core.errors import ApiError, conflict, not_found
from app.db.models import CloudAccount, Job
from app.deps import Ctx, engineer, viewer
from app.services.common import add_audit
from app.services.jobs import runner
from app.services.serializers import job_out

router = APIRouter(tags=["jobs"])

ACTIVE = ("queued", "running")


class TriggerScanBody(BaseModel):
    cloud_account_id: uuid.UUID | None = None


async def _get_job(ctx: Ctx, job_id: str, kinds: tuple[str, ...] | None = None) -> dict[str, Any]:
    try:
        jid = uuid.UUID(job_id)
    except ValueError as exc:
        raise not_found("job") from exc
    async with ctx.tx() as s:
        query = select(Job).where(Job.id == jid, Job.org_id == ctx.org_id)
        if kinds:
            query = query.where(Job.kind.in_(kinds))
        job = (await s.execute(query)).scalar_one_or_none()
    if job is None:
        raise not_found("job")
    return job_out(job)


@router.get("/jobs/{job_id}")
async def get_job(job_id: str, ctx: Ctx = viewer) -> dict[str, Any]:
    return await _get_job(ctx, job_id)


@router.post("/scans/trigger", status_code=202)
async def trigger_scan(body: TriggerScanBody | None = None, ctx: Ctx = engineer) -> dict[str, Any]:
    body = body or TriggerScanBody()
    async with ctx.tx() as s:
        query = select(CloudAccount.id).where(CloudAccount.org_id == ctx.org_id)
        if body.cloud_account_id:
            query = query.where(CloudAccount.id == body.cloud_account_id)
        if not (await s.execute(query)).scalars().first():
            if body.cloud_account_id:
                raise not_found("cloud account")
            raise ApiError(409, "no_cloud_account", "Connect an AWS account before scanning")
        active = (
            await s.execute(
                select(Job.id).where(
                    Job.org_id == ctx.org_id, Job.kind.in_(["scan", "demo_reset"]), Job.status.in_(ACTIVE)
                )
            )
        ).scalars().first()
        if active is not None:
            raise conflict("scan_in_progress", f"A scan is already running (job {active})")
        add_audit(
            s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="scan_triggered",
            target_id=str(body.cloud_account_id) if body.cloud_account_id else None,
        )
    payload = {"cloud_account_id": str(body.cloud_account_id)} if body.cloud_account_id else {}
    job_id = await runner.submit("scan", ctx.org_id, ctx.user_id, payload)
    return {"job_id": str(job_id)}


@router.get("/scans/{job_id}/status")
async def scan_status(job_id: str, ctx: Ctx = viewer) -> dict[str, Any]:
    return await _get_job(ctx, job_id, ("scan", "demo_reset"))
