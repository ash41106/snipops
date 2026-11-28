"""Verified savings: compare pre/post-merge run-rates from billing data (SPEC §9)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from worker.domain import DiscoveredResource, LedgerVerification
from worker.providers.base import ICloudProvider

DAYS_PER_MONTH = 30.4375
WINDOW_DAYS: dict[str, int] = {"T+7d": 7, "T+30d": 30}


def _day(d: datetime) -> date:
    return (d.astimezone(UTC) if d.tzinfo else d.replace(tzinfo=UTC)).date()


def _sum_rows(rows: list[dict[str, Any]], start: date, end: date) -> tuple[float, int]:
    """Sum rows with ``start <= date < end``; returns (total_usd, row_count)."""
    total, n = 0.0, 0
    for r in rows:
        try:
            d = date.fromisoformat(str(r["date"])[:10])
        except (KeyError, ValueError):
            continue
        if start <= d < end:
            total += float(r.get("amount_usd", 0.0))
            n += 1
    return total, n


async def verify_savings(
    *,
    cloud: ICloudProvider,
    resource: DiscoveredResource,
    merged_at: datetime,
    predicted_monthly_usd: float,
    window: Literal["T+7d", "T+30d"],
    as_of: datetime,
    simulated: bool = False,
) -> LedgerVerification:
    """Compare ``N`` days before the merge day with ``N`` days after it (merge day excluded)."""
    n = WINDOW_DAYS[window]
    merge_day = _day(merged_at)
    pre_start, pre_end = merge_day - timedelta(days=n), merge_day
    post_start = merge_day + timedelta(days=1)
    post_end = min(post_start + timedelta(days=n), _day(as_of))
    post_days = max((post_end - post_start).days, 0)

    fetch_start = datetime.combine(pre_start, datetime.min.time(), tzinfo=UTC)
    fetch_end = datetime.combine(max(post_end, post_start), datetime.min.time(), tzinfo=UTC)
    rows = await cloud.get_cost_and_usage(resource.resource_id, fetch_start, fetch_end)

    pre_total, pre_rows = _sum_rows(rows, pre_start, pre_end)
    post_total, post_rows = _sum_rows(rows, post_start, post_end)
    estimated = sum(1 for r in rows if r.get("estimated"))

    if pre_rows or post_rows:
        method: Literal["ce_resource_level", "ce_usage_type", "config_pricing"] = "ce_resource_level"
        pre_rate = pre_total / n * DAYS_PER_MONTH
        post_rate = post_total / post_days * DAYS_PER_MONTH if post_days else 0.0
        note = "Cost Explorer resource-level daily rows"
    else:
        method = "config_pricing"
        pre_rate = resource.monthly_cost_usd
        post_rate = max(0.0, pre_rate - predicted_monthly_usd)
        note = "No billing rows available; run-rates derived from configured pricing (not independent proof)"

    verified = max(0.0, pre_rate - post_rate)
    variance = (verified - predicted_monthly_usd) / predicted_monthly_usd * 100.0 if predicted_monthly_usd else 0.0
    return LedgerVerification(
        verification_window=window,
        predicted_monthly_usd=predicted_monthly_usd,
        verified_monthly_usd=round(verified, 2),
        variance_pct=round(variance, 2),
        method=method,
        simulated=simulated,
        proof={
            "note": note,
            "resource_id": resource.resource_id,
            "merged_at": merged_at.isoformat(),
            "as_of": as_of.isoformat(),
            "pre_window": {"start": pre_start.isoformat(), "end_exclusive": pre_end.isoformat(), "days": n,
                           "rows": pre_rows, "total_usd": round(pre_total, 4)},
            "post_window": {"start": post_start.isoformat(), "end_exclusive": post_end.isoformat(),
                            "days": post_days, "rows": post_rows, "total_usd": round(post_total, 4)},
            "pre_monthly_run_rate_usd": round(pre_rate, 2),
            "post_monthly_run_rate_usd": round(post_rate, 2),
            "days_per_month": DAYS_PER_MONTH,
            "estimated_rows": estimated,
            "rows": rows,
        },
    )
