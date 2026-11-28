"""Celery application (production task mode: ``SNIPOPS_TASK_MODE=celery``).

Run a worker with ``celery -A worker.celery_app worker -l info`` and the scheduler with
``celery -A worker.celery_app beat -l info``. In ``inline`` mode the same task bodies
(``worker.tasks``) run as asyncio background tasks inside the API process instead.
"""

from __future__ import annotations

import os

from celery import Celery
from celery.schedules import crontab

BROKER_URL = os.environ.get("SNIPOPS_REDIS_URL", "redis://localhost:6379/0")

celery_app = Celery("snipops", broker=BROKER_URL, backend=BROKER_URL, include=["worker.tasks"])
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_time_limit=60 * 60,
    task_soft_time_limit=55 * 60,
    result_expires=24 * 3600,
    broker_connection_retry_on_startup=True,
    task_routes={
        "snipops.execute_job": {"queue": "jobs"},
        "snipops.scan": {"queue": "jobs"},
        "snipops.remediation": {"queue": "jobs"},
        "snipops.verification": {"queue": "jobs"},
        "snipops.demo_reset": {"queue": "jobs"},
        "snipops.verify_due_savings": {"queue": "beat"},
        "snipops.cleanup_expired_demos": {"queue": "beat"},
        "snipops.scheduled_scans": {"queue": "beat"},
    },
    task_default_queue="jobs",
    beat_schedule={
        "verify-due-savings-hourly": {"task": "snipops.verify_due_savings", "schedule": crontab(minute=15)},
        "cleanup-expired-demos": {"task": "snipops.cleanup_expired_demos", "schedule": crontab(minute="*/30")},
        "nightly-scans": {"task": "snipops.scheduled_scans", "schedule": crontab(hour=3, minute=0)},
    },
)

__all__ = ["celery_app"]
