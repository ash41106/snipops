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
        {"CPUUtilization": _series("CPUUtilization", [5, 10, 15, 12]),
         "mem_used_percent": _series("mem_used_percent", [10, 10, 10, 10])},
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


def test_smaller_ram_without_memory_metric_is_inconclusive():
    r = replay_rightsize(
        {"CPUUtilization": _series("CPUUtilization", [5, 10, 15, 12])},
        current_type="m6i.2xlarge", target_type="m6i.large", current_spec=BIG, target_spec=SMALL,
    )
    assert r is not None and not r["passed"] and r["verdict"] == "inconclusive"
    md = replay_markdown(r)
    assert "INCONCLUSIVE" in md and "Warning" in md and "FAILED" not in md
    # same RAM: no memory risk, so it can still pass without the metric
    same = replay_rightsize(
        {"CPUUtilization": _series("CPUUtilization", [5, 10])},
        current_type="c6i.2xlarge", target_type="m6i.large", current_spec={"vcpu": 8, "ram_gb": 8},
        target_spec=SMALL,
    )
    assert same is not None and same["passed"] and same["verdict"] == "passed"


def test_network_uses_each_series_own_period():
    def net(name, values, period):
        return MetricSeries(metric=name, namespace="AWS/EC2", unit="bytes", period_seconds=period,
                            timestamps=[T0 + timedelta(seconds=period * i) for i in range(len(values))], values=values)

    gb = 1e9 / 8  # bytes that make 1 Gb
    series = {
        "CPUUtilization": MetricSeries(metric="CPUUtilization", namespace="AWS/EC2", unit="percent",
                                       period_seconds=300, timestamps=[T0], values=[5.0]),
        "mem_used_percent": MetricSeries(metric="mem_used_percent", namespace="CWAgent", unit="percent",
                                         period_seconds=300, timestamps=[T0], values=[5.0]),
        # 0.5 Gbps in for 5 minutes, sampled every 60 s
        "NetworkIn": net("NetworkIn", [0.5 * gb * 60] * 5, 60),
        # 0.1 Gbps out, one 300 s sample
        "NetworkOut": net("NetworkOut", [0.1 * gb * 300], 300),
    }
    r = replay_rightsize(series, current_type="m6i.2xlarge", target_type="m6i.large", current_spec=BIG,
                         target_spec=SMALL)
    assert r is not None
    assert abs(r["network"]["peak_gbps"] - 0.6) < 1e-6  # not 0.5 + 0.1*5 (wrong period) nor 0.5/5
    assert r["network"]["minutes_over_baseline"] == 0


def test_network_over_baseline_fails():
    gb = 1e9 / 8
    def net(name, v, period):
        return MetricSeries(metric=name, namespace="AWS/EC2", unit="bytes", period_seconds=period,
                            timestamps=[T0], values=[v])
    series = {"CPUUtilization": net("CPUUtilization", 5.0, 300), "mem_used_percent": net("mem_used_percent", 5.0, 300),
              "NetworkIn": net("NetworkIn", 2.0 * gb * 300, 300)}
    r = replay_rightsize(series, current_type="m6i.2xlarge", target_type="m6i.large", current_spec=BIG,
                         target_spec=SMALL)
    assert r is not None and not r["passed"] and r["network"]["minutes_over_baseline"] == 5
