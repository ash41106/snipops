"""PELT changepoint detection and the 4-state workload classifier (SPEC §5.2).

Changepoints
------------
``ruptures.Pelt(model="rbf", min_size=4)`` on 6-hour means (``min_size`` = one day). The signal is
z-scored with a level-aware scale ``max(std, 0.1 * |mean|)`` so the penalty is unit-free: the default
:data:`DEFAULT_PENALTY` = 10 sits far above the cost reduction of pure noise or of daily/weekly
seasonality (0 changepoints on steady and seasonal series, see tests) and far below a real
45 % -> 1 % regime change. Reported changepoints must also move the mean by >= 10 %.

Classifier (first match wins)
-----------------------------
DEAD            EC2: trailing near-zero CPU >= 30 d, or a near-zero plateau after a PELT drop >= 21 d
                (vetoed when a confirmed monthly spike cycle exists); RDS: DatabaseConnections == 0
                for >= 21 consecutive days.
BURSTY_CRON     P50 CPU < 10 and P99.9 CPU > 55 (needs >= 30 d of history).
OVERPROVISIONED EC2: P99.9 CPU < 45 with memory headroom (P99.9 mem < 60 % or no memory metric);
                RDS: P99.9 CPU < 15 and P99.9 memory-used < 35 % (i.e. freeable > 65 %).
HEALTHY         otherwise.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import numpy as np
import ruptures as rpt
from ruptures.costs import CostRbf
from ruptures.exceptions import NotEnoughPoints

from worker.domain import (
    Changepoint,
    ChangepointResult,
    DiscoveredResource,
    MetricSeries,
    ResourceType,
    SeriesStats,
    WorkloadAnalysis,
    WorkloadClass,
)
from worker.ml.stl_analyzer import analyze_series, clean_arrays, daily_buckets

DEFAULT_PENALTY = 10.0
MIN_CHANGE_RELATIVE = 0.10
DROP_RELATIVE = -0.30  # a "drop" is a >= 30 % fall of the segment mean
MIN_BUCKETS = 16

NEAR_ZERO_DAY_MEAN = 2.5  # percent CPU
NEAR_ZERO_DAY_MAX = 10.0
DEAD_FLATLINE_DAYS = 30.0
DEAD_PLATEAU_DAYS = 21.0
DEAD_RDS_ZERO_CONN_DAYS = 21.0
MIN_HISTORY_DAYS = 30.0
BURSTY_P50_MAX = 10.0
BURSTY_P999_MIN = 55.0
OVERPROV_EC2_P999_MAX = 45.0
OVERPROV_EC2_MEM_MAX = 60.0
OVERPROV_RDS_CPU_P999_MAX = 15.0
OVERPROV_RDS_MEM_USED_MAX = 35.0

CPU = "CPUUtilization"
MEM = "mem_used_percent"
NET_TOTAL = "NetworkInOut"
CONNECTIONS = "DatabaseConnections"
FREEABLE = "FreeableMemory"


def _fmt_day(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%d")


def _resample_buckets(
    timestamps: Sequence[datetime], values: Sequence[float], hours: int
) -> tuple[np.ndarray, np.ndarray]:
    """Bucket means aligned to epoch multiples of ``hours`` (gaps linearly interpolated)."""
    t, v = clean_arrays(timestamps, values)
    if v.size == 0:
        return np.empty(0), np.empty(0)
    step = hours * 3600.0
    b = np.floor(t / step).astype(int)
    b0 = int(b[0])
    idx = b - b0
    n = int(idx[-1]) + 1
    sums = np.zeros(n)
    cnt = np.zeros(n)
    np.add.at(sums, idx, v)
    np.add.at(cnt, idx, 1.0)
    have = cnt > 0
    out = np.empty(n)
    out[have] = sums[have] / cnt[have]
    if not have.all():
        pos = np.arange(n)
        out[~have] = np.interp(pos[~have], pos[have], out[have])
    starts = (b0 + np.arange(n)) * step
    return starts, out


class FastCostRbf(CostRbf):
    """ruptures' rbf cost with O(1) segment costs instead of re-summing a Gram sub-matrix.

    PELT asks for hundreds of thousands of segment costs. Prefix sums of the Gram matrix (and of its
    diagonal) turn each one into four lookups; the kernel, median heuristic and clipping are ruptures' own.
    """

    def fit(self, signal: np.ndarray) -> FastCostRbf:
        super().fit(signal)
        gram = self.gram
        n = gram.shape[0]
        self._block = np.zeros((n + 1, n + 1))
        self._block[1:, 1:] = gram.cumsum(axis=0).cumsum(axis=1)
        self._diag = np.concatenate(([0.0], np.cumsum(np.diagonal(gram))))
        return self

    def error(self, start: int, end: int) -> float:
        if end - start < self.min_size:
            raise NotEnoughPoints
        b = self._block
        block = b[end, end] - b[start, end] - b[end, start] + b[start, start]
        return float(self._diag[end] - self._diag[start] - block / (end - start))


def detect_changepoints(
    timestamps: Sequence[datetime],
    values: Sequence[float],
    *,
    resample_hours: int = 6,
    penalty: float | None = None,
) -> ChangepointResult:
    """PELT(rbf) on ``resample_hours`` means; see the module docstring for the penalty rationale."""
    pen = DEFAULT_PENALTY if penalty is None else float(penalty)
    starts, x = _resample_buckets(timestamps, values, resample_hours)
    result = ChangepointResult(resample_hours=resample_hours, penalty=pen)
    if x.size < MIN_BUCKETS or float(np.ptp(x)) <= 1e-12:
        if x.size:
            result.post_change_plateau_mean = None
        return result

    scale = max(float(x.std()), 0.1 * abs(float(x.mean())), 1e-9)
    z = ((x - x.mean()) / scale).reshape(-1, 1)
    bkps = rpt.Pelt(custom_cost=FastCostRbf(), min_size=4, jump=1).fit(z).predict(pen=pen)
    edges = [0, *[b for b in bkps if 0 < b < x.size], x.size]

    found: list[Changepoint] = []
    for i in range(1, len(edges) - 1):
        before = float(x[edges[i - 1] : edges[i]].mean())
        after = float(x[edges[i] : edges[i + 1]].mean())
        rel = (after - before) / max(abs(before), 1e-9)
        if abs(rel) >= MIN_CHANGE_RELATIVE:
            found.append(
                Changepoint(
                    timestamp=datetime.fromtimestamp(float(starts[edges[i]]), UTC),
                    mean_before=before,
                    mean_after=after,
                    relative_change=rel,
                )
            )
    result.changepoints = found
    drops = [c for c in found if c.relative_change <= DROP_RELATIVE]
    if drops:
        latest = drops[-1]
        last_ts = datetime.fromtimestamp(float(starts[-1]) + resample_hours * 3600.0, UTC)
        result.latest_drop = latest
        result.days_since_latest_drop = (last_ts - latest.timestamp).total_seconds() / 86400.0
        cut = int(np.searchsorted(starts, latest.timestamp.timestamp()))
        result.post_change_plateau_mean = float(x[cut:].mean())
    return result


def _trailing_run_days(days: list[datetime], flags: np.ndarray) -> float:
    """Length (in days) of the run of consecutive ``True`` days that ends at the last day."""
    run = 0
    prev: datetime | None = None
    for d, ok in zip(reversed(days), reversed(flags.tolist()), strict=False):
        if not ok:
            break
        if prev is not None and (prev - d) != timedelta(days=1):
            break
        run += 1
        prev = d
    return float(run)


def _stats(metric: str, s: MetricSeries) -> SeriesStats:
    return analyze_series(metric, s.timestamps, s.values, percent_metric=s.unit == "percent")


def _combine_network(series: dict[str, MetricSeries]) -> MetricSeries | None:
    a, b = series.get("NetworkIn"), series.get("NetworkOut")
    if a is None and b is None:
        return None
    acc: dict[datetime, float] = {}
    for s in (a, b):
        if s is None:
            continue
        for ts, v in zip(s.timestamps, s.values, strict=False):
            acc[ts] = acc.get(ts, 0.0) + float(v)
    base = a or b
    assert base is not None
    ts_sorted = sorted(acc)
    return MetricSeries(
        metric=NET_TOTAL,
        namespace=base.namespace,
        unit="bytes_per_period",
        period_seconds=base.period_seconds,
        timestamps=ts_sorted,
        values=[acc[t] for t in ts_sorted],
    )


def rds_memory_used_series(resource: DiscoveredResource, s: MetricSeries) -> MetricSeries | None:
    """Convert ``FreeableMemory`` (bytes) into ``mem_used_percent`` using the instance RAM."""
    ram_gb = resource.specs.get("ram_gb")
    if not ram_gb:
        return None
    total = float(ram_gb) * 1024.0**3
    used = [float(np.clip(100.0 * (1.0 - float(v) / total), 0.0, 100.0)) for v in s.values]
    return MetricSeries(
        metric=MEM,
        namespace=s.namespace,
        unit="percent",
        period_seconds=s.period_seconds,
        timestamps=list(s.timestamps),
        values=used,
    )


def analyze_workload(
    resource: DiscoveredResource, series: dict[str, MetricSeries], *, now: datetime
) -> WorkloadAnalysis:
    """STL + FFT statistics, PELT changepoints and the deterministic 4-state classification."""
    rtype = resource.resource_type
    is_rds = rtype == ResourceType.RDS_INSTANCE
    if rtype not in (ResourceType.EC2_INSTANCE, ResourceType.RDS_INSTANCE):
        return WorkloadAnalysis(
            resource_id=resource.resource_id,
            workload_class=WorkloadClass.HEALTHY,
            reasons=[f"{rtype.value} is not a compute/database resource; no workload classification"],
            window_days=0.0,
        )

    stats: dict[str, SeriesStats] = {}
    for name, s in series.items():
        if s.values:
            stats[name] = _stats(name, s)
    if (net := _combine_network(series)) is not None and net.values:
        stats[NET_TOTAL] = analyze_series(NET_TOTAL, net.timestamps, net.values, percent_metric=False)

    has_mem = False
    if is_rds:
        free = series.get(FREEABLE)
        mem = rds_memory_used_series(resource, free) if free and free.values else None
        if mem is not None:
            stats[MEM] = _stats(MEM, mem)
            has_mem = True
    else:
        has_mem = MEM in stats

    cpu_series = series.get(CPU)
    cpu = stats.get(CPU)
    if cpu_series is None or cpu is None or cpu.n_points == 0:
        return WorkloadAnalysis(
            resource_id=resource.resource_id,
            workload_class=WorkloadClass.HEALTHY,
            reasons=["No CPUUtilization data available; workload not classified"],
            stats=stats,
            window_days=0.0,
            has_memory_metric=has_mem,
        )

    window = cpu.window_days
    cps = detect_changepoints(cpu_series.timestamps, cpu_series.values)
    reasons: list[str] = []

    # Trailing near-zero run (CPU for EC2, connections for RDS).
    if is_rds:
        conn = series.get(CONNECTIONS)
        if conn is not None and conn.values:
            days, mx = daily_buckets(conn.timestamps, conn.values, how="max")
            zero_days = _trailing_run_days(days, mx == 0)
        else:
            zero_days = 0.0
    else:
        days, mean_d = daily_buckets(cpu_series.timestamps, cpu_series.values, how="mean")
        _, max_d = daily_buckets(cpu_series.timestamps, cpu_series.values, how="max")
        zero_days = _trailing_run_days(days, (mean_d <= NEAR_ZERO_DAY_MEAN) & (max_d <= NEAR_ZERO_DAY_MAX))

    drop = cps.latest_drop
    drop_txt = (
        f"PELT changepoint {_fmt_day(drop.timestamp)}: {drop.mean_before:.1f} % → {drop.mean_after:.1f} %"
        if drop
        else None
    )
    cron_confirmed = cpu.monthly_cycle_detected
    wclass = WorkloadClass.HEALTHY

    dead = False
    if is_rds:
        if zero_days >= DEAD_RDS_ZERO_CONN_DAYS:
            dead = True
            reasons.append(f"DatabaseConnections == 0 for {zero_days:.0f} consecutive days")
            reasons.append(f"P99.9 CPU {cpu.p999:.1f} % over {window:.0f} d")
    elif not cron_confirmed:
        plateau_dead = (
            drop is not None
            and cps.post_change_plateau_mean is not None
            and cps.post_change_plateau_mean <= NEAR_ZERO_DAY_MEAN
            and (cps.days_since_latest_drop or 0.0) >= DEAD_PLATEAU_DAYS
            and zero_days >= DEAD_PLATEAU_DAYS
        )
        if plateau_dead and drop_txt:
            dead = True
            reasons.append(drop_txt)
            reasons.append(f"Near-zero CPU (≤ {NEAR_ZERO_DAY_MEAN} %) for {zero_days:.0f} consecutive days")
        elif zero_days >= DEAD_FLATLINE_DAYS:
            dead = True
            reasons.append(f"CPU flatlined near zero for {zero_days:.0f} consecutive days")
            reasons.append(f"P99.9 CPU {cpu.p999:.1f} % over {window:.0f} d")

    if dead:
        wclass = WorkloadClass.DEAD
    elif window < MIN_HISTORY_DAYS:
        reasons.append(f"Insufficient history ({window:.0f} d < {MIN_HISTORY_DAYS:.0f} d) to propose changes")
    elif cpu.p50 < BURSTY_P50_MAX and cpu.p999 > BURSTY_P999_MIN:
        wclass = WorkloadClass.BURSTY_CRON
        reasons.append(
            f"P50 CPU {cpu.p50:.1f} % but P99.9 CPU {cpu.p999:.1f} % over {window:.0f} d (periodic bursts)"
        )
        if cron_confirmed:
            when = ", ".join(_fmt_day(t) for t in cpu.spike_timestamps[:6])
            reasons.append(f"Spikes recur on the same day of month (~720 h cycle): {when}")
    else:
        mem_stats = stats.get(MEM)
        if is_rds:
            ok = (
                cpu.p999 < OVERPROV_RDS_CPU_P999_MAX
                and mem_stats is not None
                and mem_stats.p999 < OVERPROV_RDS_MEM_USED_MAX
            )
            if ok and mem_stats is not None:
                wclass = WorkloadClass.OVERPROVISIONED
                reasons.append(f"P99.9 CPU {cpu.p999:.1f} % over {window:.0f} d")
                reasons.append(f"P99.9 memory used {mem_stats.p999:.1f} % (freeable ≥ {100 - mem_stats.p999:.0f} %)")
        else:
            mem_ok = mem_stats is None or mem_stats.p999 < OVERPROV_EC2_MEM_MAX
            if cpu.p999 < OVERPROV_EC2_P999_MAX and mem_ok:
                wclass = WorkloadClass.OVERPROVISIONED
                reasons.append(f"P99.9 CPU {cpu.p999:.1f} % over {window:.0f} d")
                if mem_stats is not None:
                    reasons.append(f"P99.9 memory {mem_stats.p999:.1f} % over {mem_stats.window_days:.0f} d")
                else:
                    reasons.append("Memory metric unavailable (no CloudWatch agent)")
        if wclass == WorkloadClass.HEALTHY:
            reasons.append(f"P99.9 CPU {cpu.p999:.1f} % over {window:.0f} d (P50 {cpu.p50:.1f} %)")
    if drop_txt and drop_txt not in reasons:
        reasons.append(drop_txt)

    return WorkloadAnalysis(
        resource_id=resource.resource_id,
        workload_class=wclass,
        reasons=reasons,
        stats=stats,
        changepoints=cps,
        window_days=window,
        has_memory_metric=has_mem,
        days_near_zero=zero_days,
    )
