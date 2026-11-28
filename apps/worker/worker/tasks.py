"""Task bodies shared by the Celery worker and the API's inline runner.

Every Celery task wraps an ``async`` function and runs it on a fresh event loop with a fresh
database engine (async engines must not be shared across event loops). The inline runner
(``app.services.jobs.JobRunner``) awaits ``execute_job`` directly as an asyncio task.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from worker.celery_app import celery_app

logger = logging.getLogger(__name__)

T = TypeVar("T")
JOB_KINDS = ("scan", "remediation", "verification", "demo_reset")


async def _with_fresh_db(fn: Callable[[], Awaitable[T]]) -> T:
    from app.core.config import get_settings
    from app.db.session import close_db, init_db

    init_db(get_settings().database_url)
    try:
        return await fn()
    finally:
        await close_db()


def _run(fn: Callable[[], Awaitable[T]]) -> T:
    return asyncio.run(_with_fresh_db(fn))


async def execute_job(kind: str, org_id: str, job_id: str, payload: dict[str, Any] | None = None) -> None:
    """Run one tracked job (status/steps persisted in ``jobs``)."""
    from app.services.jobs import execute_job as _execute

    if kind not in JOB_KINDS:
        raise ValueError(f"unknown job kind {kind!r}")
    await _execute(kind, uuid.UUID(org_id), uuid.UUID(job_id), payload or {})


async def verify_due_savings() -> int:
    """T+7d / T+30d verification for every org with merged PRs."""
    from app.db.system import list_merged_pr_refs
    from app.services.ledger import verify_due_for_org

    created = 0
    for org_id in sorted({org for org, _ in await list_merged_pr_refs()}):
        try:
            created += await verify_due_for_org(org_id)
        except Exception:
            logger.exception("savings verification failed for org %s", org_id)
    return created


async def cleanup_expired_demos() -> int:
    from app.services.demo import cleanup_expired_demos as _cleanup

    return await _cleanup()


async def scheduled_scans() -> int:
    """Queue a scan job for every org with a connected (non-demo) cloud account."""
    from app.db.models import CloudAccount
    from app.db.session import tenant_session
    from app.db.system import list_cloud_account_refs
    from app.services.jobs import SCAN_LOCK, JobBusy, runner
    from sqlalchemy import select

    queued = 0
    for org_id in sorted({org for org, _ in await list_cloud_account_refs()}):
        async with tenant_session(org_id) as s:
            live = (
                await s.execute(
                    select(CloudAccount.id).where(CloudAccount.org_id == org_id, CloudAccount.provider != "demo_aws")
                )
            ).scalars().first()
        if live is not None:
            try:
                await runner.submit("scan", org_id, None, {}, lock_key=SCAN_LOCK)
            except JobBusy:
                continue
            queued += 1
    return queued


@celery_app.task(name="snipops.execute_job", bind=True, max_retries=0)
def execute_job_task(self: Any, kind: str, org_id: str, job_id: str, payload: dict[str, Any] | None = None) -> None:
    _run(lambda: execute_job(kind, org_id, job_id, payload))


def _kind_task(kind: str) -> Callable[..., None]:
    def run(org_id: str, job_id: str, payload: dict[str, Any] | None = None) -> None:
        _run(lambda: execute_job(kind, org_id, job_id, payload))

    run.__name__ = f"{kind}_task"
    return celery_app.task(name=f"snipops.{kind}")(run)


scan_task = _kind_task("scan")
remediation_task = _kind_task("remediation")
verification_task = _kind_task("verification")
demo_reset_task = _kind_task("demo_reset")


@celery_app.task(name="snipops.verify_due_savings")
def verify_due_savings_task() -> int:
    return _run(verify_due_savings)


@celery_app.task(name="snipops.cleanup_expired_demos")
def cleanup_expired_demos_task() -> int:
    return _run(cleanup_expired_demos)


@celery_app.task(name="snipops.scheduled_scans")
def scheduled_scans_task() -> int:
    return _run(scheduled_scans)
