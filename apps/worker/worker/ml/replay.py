"""Shadow load replay: re-run the observed telemetry against a proposed smaller instance.

Compute Optimizer and most tools say "P95 CPU is low, go smaller". This module replays *every*
sample of the observation window against the target's capacity and reports what would have
happened: how many minutes it would have run hot or saturated, the single worst moment, and, for
burstable targets (t2/t3/t3a/t4g), whether its CPU-credit balance would have run out.

The model is deliberately simple and explainable:

* CPU: ``target_pct = observed_pct * current_vcpu / target_vcpu`` (work is conserved).
* Memory (only when the CloudWatch agent publishes ``mem_used_percent``):
  ``target_pct = observed_pct * current_ram / target_ram``.
* Network: observed bytes per period against the target's *baseline* bandwidth.
* Burstable CPU credits: the balance starts full, earns ``baseline`` and spends the projected
  utilization each period; it is "exhausted" when the balance hits zero.

Everything is pure (no I/O) so it runs inside the detectors and in tests.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from worker.domain import MetricSeries

HOT_PCT = 80.0  # "running hot" threshold for the target
SATURATED_PCT = 100.0  # the target could not have served this sample

# Baseline CPU % per vCPU for burstable families (AWS published values). Unknown sizes fall back
# to 20 %, the most common baseline.
_BURST_BASELINE: dict[str, float] = {
    "nano": 5.0,
    "micro": 10.0,
    "small": 20.0,
    "medium": 20.0,
    "large": 30.0,
    "xlarge": 40.0,
    "2xlarge": 40.0,
}
_BURSTABLE_FAMILIES = ("t2", "t3", "t3a", "t4g", "db.t3", "db.t4g")


def _is_burstable(instance_type: str) -> bool:
    family = instance_type.rsplit(".", 1)[0]
    return family in _BURSTABLE_FAMILIES


def _baseline_pct(instance_type: str) -> float:
    return _BURST_BASELINE.get(instance_type.rsplit(".", 1)[-1], 20.0)


def _spec_value(spec: Any, name: str) -> float:
    value = spec.get(name) if isinstance(spec, dict) else getattr(spec, name, None)
    return float(value or 0.0)


def replay_rightsize(
    series: dict[str, MetricSeries],
    *,
    current_type: str,
    target_type: str,
    current_spec: Any,
    target_spec: Any,
) -> dict[str, Any] | None:
    """Replay the window against ``target_type``. ``None`` when there is no CPU telemetry.

    ``current_spec`` / ``target_spec`` are :class:`~worker.pricing.catalog.InstanceSpec` objects
    or dicts with ``vcpu``, ``ram_gb`` and ``net_gbps_baseline``.
    """
    cpu = series.get("CPUUtilization")
    if cpu is None or not cpu.values:
        return None
    cur_vcpu, tgt_vcpu = _spec_value(current_spec, "vcpu"), _spec_value(target_spec, "vcpu")
    if cur_vcpu <= 0 or tgt_vcpu <= 0:
        return None
    period_min = max(1, cpu.period_seconds // 60)
    scale = cur_vcpu / tgt_vcpu

    projected = [max(0.0, float(v)) * scale for v in cpu.values]
    peak_idx = max(range(len(projected)), key=projected.__getitem__)
    hot = sum(1 for v in projected if v >= HOT_PCT)
    saturated = sum(1 for v in projected if v >= SATURATED_PCT)
    total_minutes = len(projected) * period_min

    result: dict[str, Any] = {
        "model": "work-conserving replay",
        "current_type": current_type,
        "target_type": target_type,
        "samples": len(projected),
        "period_minutes": period_min,
        "minutes_simulated": total_minutes,
        "cpu": {
            "peak_pct": round(projected[peak_idx], 1),
            "peak_at": _iso(cpu.timestamps[peak_idx]) if peak_idx < len(cpu.timestamps) else None,
            "observed_peak_pct": round(float(cpu.values[peak_idx]), 1),
            "minutes_hot": hot * period_min,
            "minutes_saturated": saturated * period_min,
        },
        "checks": [],
    }
    checks: list[dict[str, Any]] = [
        {
            "name": "cpu",
            "passed": saturated == 0,
            "detail": f"peak {result['cpu']['peak_pct']}% of {target_type} capacity; "
            f"{saturated * period_min} min saturated, {hot * period_min} min above {HOT_PCT:.0f}%",
        }
    ]

    mem = series.get("mem_used_percent")
    cur_ram, tgt_ram = _spec_value(current_spec, "ram_gb"), _spec_value(target_spec, "ram_gb")
    if mem is not None and mem.values and cur_ram > 0 and tgt_ram > 0:
        mem_proj = [max(0.0, float(v)) * cur_ram / tgt_ram for v in mem.values]
        mem_peak = max(mem_proj)
        mem_over = sum(1 for v in mem_proj if v >= SATURATED_PCT)
        result["memory"] = {"peak_pct": round(mem_peak, 1), "minutes_oom": mem_over * period_min}
        checks.append(
            {
                "name": "memory",
                "passed": mem_over == 0,
                "detail": f"peak {mem_peak:.1f}% of {tgt_ram:g} GiB; {mem_over * period_min} min out of memory",
            }
        )
    elif 0 < tgt_ram < cur_ram:
        # Shrinking RAM blind: nothing proves the workload fits, so the replay cannot pass.
        result["inconclusive"] = True
        checks.append({"name": "memory", "passed": None,
                       "detail": f"no memory metric (CloudWatch agent) and {target_type} has less RAM "
                       f"({tgt_ram:g} GiB vs {cur_ram:g} GiB); memory fit is unproven"})
    else:
        checks.append({"name": "memory", "passed": None, "detail": "no memory metric (CloudWatch agent); not simulated"})

    tgt_net = _spec_value(target_spec, "net_gbps_baseline")
    net_in, net_out = series.get("NetworkIn"), series.get("NetworkOut")
    if tgt_net > 0 and (net_in or net_out):
        # Each direction has its own sampling period: convert to Gbps per series, then add them on a
        # common minute grid (a 300 s sample covers five 60 s samples).
        per_min: dict[int, float] = {}
        for s in (net_in, net_out):
            if s is None or not s.values:
                continue
            p_s = max(1, int(s.period_seconds or 60))
            step = max(1, p_s // 60)
            for i, v in enumerate(s.values):
                g = max(0.0, float(v)) * 8 / 1e9 / p_s
                for k in range(i * step, (i + 1) * step):
                    per_min[k] = per_min.get(k, 0.0) + g
        gbps = list(per_min.values())
        peak_gbps = max(gbps) if gbps else 0.0
        over_min = sum(1 for g in gbps if g > tgt_net)
        result["network"] = {"peak_gbps": round(peak_gbps, 4), "baseline_gbps": tgt_net, "minutes_over_baseline": over_min}
        checks.append(
            {
                "name": "network",
                "passed": over_min == 0,
                "detail": f"peak {peak_gbps:.3f} Gbps vs {tgt_net:g} Gbps baseline; {over_min} min above",
            }
        )

    if _is_burstable(target_type):
        baseline = _baseline_pct(target_type)
        max_balance = baseline * 24 * 60  # one day of earned credits, in %-minutes
        balance, low, exhausted = max_balance, max_balance, 0
        for v in projected:
            balance = min(max_balance, balance + (baseline - min(v, SATURATED_PCT)) * period_min)
            if balance <= 0:
                exhausted += 1
                balance = 0.0
            low = min(low, balance)
        result["cpu_credits"] = {
            "baseline_pct": baseline,
            "lowest_balance_pct_of_max": round(100 * low / max_balance, 1),
            "minutes_exhausted": exhausted * period_min,
        }
        checks.append(
            {
                "name": "cpu_credits",
                "passed": exhausted == 0,
                "detail": f"burstable baseline {baseline:g}%; credits exhausted for {exhausted * period_min} min",
            }
        )

    result["checks"] = checks
    failed = any(c["passed"] is False for c in checks)
    result["verdict"] = "failed" if failed else ("inconclusive" if result.get("inconclusive") else "passed")
    result["passed"] = result["verdict"] == "passed"
    return result


def _iso(ts: datetime) -> str:
    return ts.isoformat()


def replay_markdown(replay: dict[str, Any]) -> str:
    """PR-ready section text."""
    verdict = "PASSED" if replay.get("passed") else (
        "INCONCLUSIVE" if replay.get("verdict") == "inconclusive" else "FAILED")
    lines = [
        f"Replayed **{replay['minutes_simulated']:,} minutes** of real telemetry against "
        f"`{replay['target_type']}`: **{verdict}**.",
        "",
        "| Check | Result | Detail |",
        "|---|---|---|",
    ]
    for c in replay.get("checks", []):
        mark = "pass" if c["passed"] else ("n/a" if c["passed"] is None else "FAIL")
        lines.append(f"| {c['name']} | {mark} | {c['detail']} |")
    if replay.get("verdict") == "inconclusive":
        lines += ["", "> **Warning:** the target has less memory and this instance reports no memory metric. "
                  "Install the CloudWatch agent (mem_used_percent) or check memory by hand before merging."]
    cpu = replay.get("cpu") or {}
    if cpu.get("peak_at"):
        lines += ["", f"Worst moment: {cpu['peak_at']} (observed {cpu['observed_peak_pct']}% CPU on "
                  f"`{replay['current_type']}` would be {cpu['peak_pct']}% on `{replay['target_type']}`)."]
    return "\n".join(lines)


__all__ = ["HOT_PCT", "SATURATED_PCT", "replay_markdown", "replay_rightsize"]
