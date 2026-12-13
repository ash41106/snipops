"""Job tracking and execution: Celery in ``celery`` mode, tracked asyncio tasks in ``inline`` mode."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.broker import ping_redis
from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.models import Job
from app.db.session import get_db, tenant_session
from app.db.system import list_org_refs
from app.services.common import now_utc

logger = logging.getLogger(__name__)

SCAN_STEPS: list[tuple[str, str]] = [
    ("scanning_aws", "Scanning AWS inventory & telemetry"),
    ("running_ml", "Running ML workload analysis"),
    ("mapping_iac", "Mapping resources to Infrastructure-as-Code"),
    ("calculating_blast_radius", "Calculating blast radius & safety scores"),
    ("completed", "Completed"),
]
STEPS_BY_KIND: dict[str, list[tuple[str, str]]] = {
    "scan": SCAN_STEPS,
    "remediation": [
        ("preparing", "Preparing remediation"),
        ("remediating", "Patching, validating & opening pull request"),
        ("saving", "Recording pull request"),
        ("completed", "Completed"),
    ],
    "verification": [("verifying", "Verifying savings against Cost Explorer"), ("completed", "Completed")],
    "demo_reset": [("resetting", "Resetting demo workspace"), *SCAN_STEPS],
}


def initial_steps(kind: str) -> list[dict[str, Any]]:
    return [
        {"key": k, "label": label, "status": "pending", "started_at": None, "finished_at": None, "detail": None}
        for k, label in STEPS_BY_KIND[kind]
    ]


SCAN_LOCK = "scan"
# Matches the Celery task time limit: a job older than this can no longer be doing any work.
STALE_LOCK_AFTER = timedelta(hours=1)
ACTIVE_STATUSES = ("queued", "running")


def remediation_lock(finding_id: uuid.UUID | str) -> str:
    return f"remediation:{finding_id}"


class JobBusy(ApiError):
    """The same work is already queued or running for this organization."""

    def __init__(self, lock_key: str) -> None:
        scan = lock_key == SCAN_LOCK
        super().__init__(
            409,
            "scan_in_progress" if scan else "remediation_in_progress",
            "A scan is already running" if scan else "A pull request is already being prepared for this finding",
        )


class BrokerUnavailable(ApiError):
    """Redis, which carries jobs to the workers, cannot be reached."""

    def __init__(self) -> None:
        super().__init__(503, "queue_unavailable", "The task queue is unavailable; please try again shortly")


async def _require_broker(url: str) -> None:
    try:
        await ping_redis(url)
    except Exception as exc:
        logger.warning("task queue unreachable: %s", exc)
        raise BrokerUnavailable() from exc


async def _release_stale_lock(org_id: uuid.UUID, lock_key: str) -> bool:
    async with tenant_session(org_id) as s:
        job = (
            await s.execute(select(Job).where(Job.org_id == org_id, Job.lock_key == lock_key))
        ).scalar_one_or_none()
        if job is None:
            return True
        created = job.created_at if job.created_at.tzinfo else job.created_at.replace(tzinfo=UTC)
        if job.status in ACTIVE_STATUSES and now_utc() - created < STALE_LOCK_AFTER:
            return False
        if job.status in ACTIVE_STATUSES:
            job.status, job.error, job.finished_at = "failed", "Job timed out", now_utc()
        job.lock_key = None
    return True


async def create_job(
    org_id: uuid.UUID, kind: str, created_by: uuid.UUID | None, lock_key: str | None = None
) -> uuid.UUID:
    """Insert a queued job. With ``lock_key`` the database guarantees only one such job at a time."""
    for attempt in (1, 2):
        job = Job(
            org_id=org_id, kind=kind, status="queued", steps=initial_steps(kind), created_by=created_by,
            lock_key=lock_key,
        )
        try:
            async with tenant_session(org_id) as s:
                s.add(job)
            return job.id
        except IntegrityError:
            if lock_key is None:
                raise
            if attempt == 2 or not await _release_stale_lock(org_id, lock_key):
                raise JobBusy(lock_key) from None
    raise AssertionError("unreachable")


async def job_is_active(org_id: uuid.UUID, lock_key: str) -> bool:
    async with tenant_session(org_id) as s:
        found = (
            await s.execute(
                select(Job.id).where(
                    Job.org_id == org_id, Job.lock_key == lock_key, Job.status.in_(ACTIVE_STATUSES)
                )
            )
        ).scalars().first()
    return found is not None


async def recover_interrupted_jobs() -> int:
    """Inline mode only: at startup no job can be running, so fail any left over from a crash."""
    recovered = 0
    for org_id, _, _ in await list_org_refs():
        async with tenant_session(org_id) as s:
            jobs = (
                await s.execute(select(Job).where(Job.org_id == org_id, Job.status.in_(ACTIVE_STATUSES)))
            ).scalars().all()
            for job in jobs:
                job.status, job.lock_key, job.finished_at = "failed", None, now_utc()
                job.error = "Interrupted by a server restart"
                recovered += 1
    return recovered


class JobFailure(Exception):
    """A job failed in an expected way; ``result`` carries diagnostics for the client."""

    def __init__(self, message: str, result: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.result = result


class JobTracker:
    """Persists step/progress updates; each update is its own short transaction."""

    def __init__(self, org_id: uuid.UUID, job_id: uuid.UUID) -> None:
        self.org_id = org_id
        self.job_id = job_id

    async def _mutate(self, fn: Any) -> None:
        async with tenant_session(self.org_id) as s:
            job = (
                await s.execute(select(Job).where(Job.id == self.job_id, Job.org_id == self.org_id))
            ).scalar_one()
            fn(job)

    async def start(self) -> None:
        def apply(job: Job) -> None:
            job.status = "running"
            job.started_at = now_utc()

        await self._mutate(apply)

    async def update(self, step: str, status: str, detail: dict[str, Any] | None = None) -> None:
        def apply(job: Job) -> None:
            steps = [dict(s) for s in (job.steps or [])]
            keys = [s["key"] for s in steps]
            if step not in keys:
                return
            ts = now_utc().isoformat()
            for entry in steps:
                if entry["key"] != step:
                    continue
                if status == "running" and not entry["started_at"]:
                    entry["started_at"] = ts
                if status in {"completed", "failed"}:
                    entry["started_at"] = entry["started_at"] or ts
                    entry["finished_at"] = ts
                entry["status"] = status
                if detail is not None:
                    entry["detail"] = detail
            job.steps = steps
            job.current_step = step
            done = sum(1 for s in steps if s["status"] == "completed")
            job.progress_pct = int(100 * done / len(steps))

        await self._mutate(apply)

    async def complete(self, result: dict[str, Any] | None) -> None:
        def apply(job: Job) -> None:
            ts = now_utc().isoformat()
            steps = [dict(s) for s in (job.steps or [])]
            for entry in steps:
                if entry["status"] != "completed":
                    entry["status"] = "completed"
                    entry["started_at"] = entry["started_at"] or ts
                    entry["finished_at"] = ts
            job.steps = steps
            job.status = "completed"
            job.lock_key = None
            job.progress_pct = 100
            job.current_step = "completed"
            job.result = result
            job.finished_at = now_utc()

        await self._mutate(apply)

    async def fail(self, error: str, result: dict[str, Any] | None = None) -> None:
        def apply(job: Job) -> None:
            ts = now_utc().isoformat()
            steps = [dict(s) for s in (job.steps or [])]
            for entry in steps:
                if entry["status"] == "running":
                    entry["status"] = "failed"
                    entry["finished_at"] = ts
                    entry["detail"] = {"error": error[:500]}
            job.steps = steps
            job.status = "failed"
            job.lock_key = None
            job.error = error[:4000]
            job.result = result
            job.finished_at = now_utc()

        await self._mutate(apply)


async def execute_job(kind: str, org_id: uuid.UUID, job_id: uuid.UUID, payload: dict[str, Any]) -> None:
    """Shared entry point for the inline runner and the Celery task."""
    from app.services import demo, ledger, remediation, scans

    tracker = JobTracker(org_id, job_id)
    await tracker.start()
    try:
        if kind == "scan":
            result = await scans.run_scan_job(org_id, tracker, payload)
        elif kind == "remediation":
            result = await remediation.run_remediation_job(org_id, tracker, payload)
        elif kind == "verification":
            result = await ledger.run_verification_job(org_id, tracker, payload)
        elif kind == "demo_reset":
            result = await demo.run_reset_job(org_id, tracker, payload)
        else:
            raise ValueError(f"unknown job kind {kind!r}")
        await tracker.complete(result)
        if kind in {"scan", "demo_reset"}:
            await _after_scan(org_id)
    except JobFailure as exc:
        await tracker.fail(str(exc), exc.result)
    except Exception as exc:
        logger.exception("job %s (%s) failed", job_id, kind)
        await tracker.fail(f"{type(exc).__name__}: {exc}")


async def _after_scan(org_id: uuid.UUID) -> None:
    """Auto-PR runs after the scan job has succeeded; its own failure must not fail the scan."""
    from app.services.auto_pr import open_auto_prs

    try:
        await open_auto_prs(org_id)
    except Exception:
        logger.exception("auto-PR pass failed for org %s", org_id)


class JobRunner:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[None]] = set()

    async def submit(
        self,
        kind: str,
        org_id: uuid.UUID,
        created_by: uuid.UUID | None,
        payload: dict[str, Any] | None = None,
        *,
        lock_key: str | None = None,
    ) -> uuid.UUID:
        payload = payload or {}
        settings = get_settings()
        if settings.task_mode == "celery":
            # Fail fast: without the broker the job would sit queued and hold its lock.
            await _require_broker(settings.redis_url)
        job_id = await create_job(org_id, kind, created_by, lock_key)
        if settings.task_mode == "celery":
            from worker.celery_app import celery_app

            try:
                await asyncio.wait_for(
                    asyncio.to_thread(
                        celery_app.send_task, "snipops.execute_job",
                        args=[kind, str(org_id), str(job_id), payload],
                        retry=False,
                    ),
                    timeout=10,
                )
            except Exception as exc:
                logger.warning("could not queue %s job %s: %s", kind, job_id, exc)
                await JobTracker(org_id, job_id).fail("Task queue unavailable")
                raise BrokerUnavailable() from exc
        else:
            task = asyncio.create_task(execute_job(kind, org_id, job_id, payload), name=f"job-{job_id}")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return job_id

    async def drain(self, timeout: float = 60.0) -> None:
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=timeout)

    async def cancel_all(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


runner = JobRunner()


def ensure_db() -> None:
    """Initialise the engine in worker processes."""
    get_db()
