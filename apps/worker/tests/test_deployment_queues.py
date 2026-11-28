"""Every queue that Celery routes tasks to must be consumed by the deployed workers."""

from __future__ import annotations

import re
from pathlib import Path

from worker.celery_app import celery_app

REPO = Path(__file__).resolve().parents[3]


def _consumed(path: str) -> set[str]:
    text = (REPO / path).read_text(encoding="utf-8")
    flags = re.findall(r'-Q"?,?\s*"?([a-z_]+(?:,[a-z_]+)*)', text)
    return {queue for group in flags for queue in group.split(",")}


def _routed() -> set[str]:
    return {route["queue"] for route in celery_app.conf.task_routes.values()} | {celery_app.conf.task_default_queue}


def test_compose_workers_consume_every_routed_queue() -> None:
    assert _routed() <= _consumed("docker-compose.yml")


def test_worker_image_default_command_consumes_every_routed_queue() -> None:
    assert _routed() <= _consumed("apps/worker/Dockerfile")
