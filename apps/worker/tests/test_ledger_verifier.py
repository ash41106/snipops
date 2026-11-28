from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from remediation_fixtures import make_resource
from worker.ledger import due_verifications, verify_savings
from worker.providers.base import ICloudProvider

MERGED = datetime(2026, 2, 10, 15, 30, tzinfo=UTC)


class FakeCloud(ICloudProvider):
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, datetime, datetime]] = []

    async def get_cost_and_usage(self, resource_id: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        self.calls.append((resource_id, start, end))
        return self.rows

    def __getattr__(self, name: str) -> Any:  # unused abstract methods
        raise AttributeError(name)


FakeCloud.__abstractmethods__ = frozenset()  # type: ignore[misc]


def _rows(pre_daily: float, post_daily: float, n: int = 7) -> list[dict[str, Any]]:
    out = []
    for i in range(1, n + 1):
        d = (MERGED - timedelta(days=i)).date().isoformat()
        out.append({"date": d, "amount_usd": pre_daily, "service": "EC2", "usage_type": "BoxUsage",
                    "resource_id": "i-0abc123", "estimated": False})
    for i in range(1, n + 1):
        d = (MERGED + timedelta(days=i)).date().isoformat()
        out.append({"date": d, "amount_usd": post_daily, "service": "EC2", "usage_type": "BoxUsage",
                    "resource_id": "i-0abc123", "estimated": i == n})
    return out


async def test_ce_math_7d() -> None:
    cloud = FakeCloud(_rows(10.0, 2.5))
    v = await verify_savings(cloud=cloud, resource=make_resource(), merged_at=MERGED, predicted_monthly_usd=220.0,
                             window="T+7d", as_of=MERGED + timedelta(days=9))
    assert v.method == "ce_resource_level" and v.verification_window == "T+7d"
    assert v.verified_monthly_usd == pytest.approx((10.0 - 2.5) * 30.4375, abs=0.01)  # 228.28
    assert v.variance_pct == pytest.approx((228.28 - 220.0) / 220.0 * 100, abs=0.01)
    p = v.proof
    assert p["pre_monthly_run_rate_usd"] == pytest.approx(304.38, abs=0.01)
    assert p["pre_window"]["rows"] == 7 and p["post_window"]["rows"] == 7 and p["estimated_rows"] == 1
    assert len(p["rows"]) == 14 and p["pre_window"]["end_exclusive"] == "2026-02-10"
    assert cloud.calls[0][0] == "i-0abc123"


async def test_verified_never_negative_and_partial_post_window() -> None:
    cloud = FakeCloud(_rows(5.0, 9.0))  # cost went up
    v = await verify_savings(cloud=cloud, resource=make_resource(), merged_at=MERGED, predicted_monthly_usd=100.0,
                             window="T+7d", as_of=MERGED + timedelta(days=9))
    assert v.verified_monthly_usd == 0.0 and v.variance_pct == -100.0
    # only 3 post days elapsed: run-rate uses 3 days, not 7
    cloud2 = FakeCloud(_rows(10.0, 4.0, 7))
    v2 = await verify_savings(cloud=cloud2, resource=make_resource(), merged_at=MERGED, predicted_monthly_usd=100.0,
                              window="T+7d", as_of=MERGED + timedelta(days=4))
    assert v2.proof["post_window"]["days"] == 3
    assert v2.proof["post_monthly_run_rate_usd"] == pytest.approx(4.0 * 30.4375, abs=0.01)


async def test_30d_and_config_pricing_fallback() -> None:
    v = await verify_savings(cloud=FakeCloud([]), resource=make_resource(), merged_at=MERGED,
                             predicted_monthly_usd=210.0, window="T+30d", as_of=MERGED + timedelta(days=40),
                             simulated=True)
    assert v.method == "config_pricing" and v.simulated and v.verification_window == "T+30d"
    assert v.verified_monthly_usd == 210.0 and v.variance_pct == 0.0
    assert "not independent proof" in v.proof["note"]


async def test_resource_removed_post_merge_counts_as_zero() -> None:
    rows = [r for r in _rows(10.0, 0.0) if r["date"] < "2026-02-10"]
    v = await verify_savings(cloud=FakeCloud(rows), resource=make_resource(), merged_at=MERGED,
                             predicted_monthly_usd=300.0, window="T+7d", as_of=MERGED + timedelta(days=10))
    assert v.verified_monthly_usd == pytest.approx(304.38, abs=0.01) and v.proof["post_window"]["rows"] == 0


def test_due_verifications() -> None:
    assert due_verifications(MERGED, MERGED + timedelta(days=3)) == []
    assert due_verifications(MERGED, MERGED + timedelta(days=8)) == ["T+7d"]
    assert due_verifications(MERGED, MERGED + timedelta(days=31)) == ["T+7d", "T+30d"]
