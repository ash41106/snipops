from datetime import UTC, datetime, timedelta

from worker.domain import MetricSeries
from worker.ml.replay import replay_markdown, replay_rightsize

T0 = datetime(2026, 9, 1, tzinfo=UTC)


def _series(name: str, values: list[float], unit: str = "percent") -> MetricSeries:
    return MetricSeries(
        metric=name,
        namespace="AWS/EC2",
        unit=unit,
        period_seconds=3600,
        timestamps=[T0 + timedelta(hours=i) for i in range(len(values))],
        values=values,
    )


BIG = {"vcpu": 8, "ram_gb": 32, "net_gbps_baseline": 2.5}
SMALL = {"vcpu": 2, "ram_gb": 8, "net_gbps_baseline": 0.75}


def test_low_load_passes_and_reports_peak():
    r = replay_rightsize(
        {"CPUUtilization": _series("CPUUtilization", [5, 10, 15, 12])},
        current_type="m6i.2xlarge", target_type="m6i.large", current_spec=BIG, target_spec=SMALL,
    )
    assert r is not None and r["passed"]
    assert r["cpu"]["peak_pct"] == 60.0  # 15 % on 8 vCPU = 60 % on 2 vCPU
    assert r["cpu"]["peak_at"] == (T0 + timedelta(hours=2)).isoformat()
    assert r["minutes_simulated"] == 4 * 60
    assert "PASSED" in replay_markdown(r)


def test_one_spike_saturates_target():
    r = replay_rightsize(
        {"CPUUtilization": _series("CPUUtilization", [5, 5, 40, 5])},
        current_type="m6i.2xlarge", target_type="m6i.large", current_spec=BIG, target_spec=SMALL,
    )
    assert r is not None and not r["passed"]
    assert r["cpu"]["minutes_saturated"] == 60
    assert "FAIL" in replay_markdown(r)


def test_memory_is_checked_when_agent_present():
    r = replay_rightsize(
        {
            "CPUUtilization": _series("CPUUtilization", [5, 5]),
            "mem_used_percent": _series("mem_used_percent", [20, 30]),
        },
        current_type="r6i.2xlarge", target_type="r6i.large", current_spec=BIG, target_spec=SMALL,
    )
    assert r is not None and not r["passed"]  # 30 % of 32 GiB does not fit in 8 GiB
    assert r["memory"]["minutes_oom"] == 60


def test_burstable_target_runs_out_of_credits():
    cpu = [30.0] * 48  # 30 % on 4 vCPU = 60 % on a 2-vCPU t3.small (baseline 20 %)
    r = replay_rightsize(
        {"CPUUtilization": _series("CPUUtilization", cpu)},
        current_type="m6i.xlarge", target_type="t3.small",
        current_spec={"vcpu": 4, "ram_gb": 16}, target_spec={"vcpu": 2, "ram_gb": 2},
    )
    assert r is not None
    credits = r["cpu_credits"]
    assert credits["baseline_pct"] == 20.0
    assert credits["minutes_exhausted"] > 0 and not r["passed"]


def test_no_cpu_series_returns_none():
    assert replay_rightsize({}, current_type="a", target_type="b", current_spec=BIG, target_spec=SMALL) is None
