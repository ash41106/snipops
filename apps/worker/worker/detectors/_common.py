"""Shared helpers for the deterministic waste detectors."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import numpy as np

from worker.domain import DiscoveredResource, MetricSeries, ResourceType

if TYPE_CHECKING:
    from worker.detectors import DetectionContext

CLOUDTRAIL_HORIZON_DAYS = 90
MB = 1_000_000.0


def as_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return None


def event_times(events: Iterable[dict[str, Any]], names: set[str], *, not_after: datetime) -> list[datetime]:
    """Timestamps (<= ``not_after``) of CloudTrail events whose ``EventName`` is in ``names``."""
    out: list[datetime] = []
    for ev in events:
        if ev.get("EventName") in names and (ts := as_utc(ev.get("EventTime"))) and ts <= not_after:
            out.append(ts)
    return sorted(out)


def of_type(ctx: DetectionContext, rtype: ResourceType) -> list[DiscoveredResource]:
    return [r for r in ctx.resources if r.resource_type == rtype]


def trailing_values(s: MetricSeries | None, days: float, now: datetime) -> tuple[list[datetime], np.ndarray]:
    """Timestamps/values of ``s`` within the last ``days`` before ``now``."""
    if s is None or not s.values:
        return [], np.empty(0)
    cutoff = now - timedelta(days=days)
    pairs = [(t, v) for t, v in zip(s.timestamps, s.values, strict=False) if t >= cutoff]
    return [p[0] for p in pairs], np.asarray([p[1] for p in pairs], dtype=float)


def p999(values: np.ndarray) -> float:
    return float(np.percentile(values, 99.9)) if values.size else 0.0


def trailing_run_days(days: Sequence[datetime], flags: Sequence[bool]) -> int:
    """Consecutive ``True`` days ending at the last day (a calendar gap breaks the run)."""
    run = 0
    prev: datetime | None = None
    for d, ok in zip(reversed(list(days)), reversed(list(flags)), strict=False):
        if not ok:
            break
        if prev is not None and (prev - d) != timedelta(days=1):
            break
        run += 1
        prev = d
    return run


def r2(x: float) -> float:
    return round(float(x), 2)
