"""Seasonality, periodicity and percentile statistics (SPEC §5.1).

Deterministic pipeline per metric series:

1. Percentiles (P50/P95/P99/P99.9/max) on the *raw* observations (numpy "linear" method).
2. Regularise onto a fixed grid (native step, hourly for CloudWatch data) with linear gap filling.
3. STL (period 24) when the series spans < 2 weeks, MSTL (periods 24 and 168) otherwise;
   Hyndman & Athanasopoulos seasonal strength ``max(0, 1 - Var(R) / Var(S + R))`` per period.
4. FFT periodogram of the detrended series: power in the 600-840 h band (monthly cycle) versus the
   median background power. A monthly cycle is only *reported* when short spikes also recur on the
   same day-of-month (+-1 day) in at least two different calendar months.
"""

from __future__ import annotations

import math
import warnings
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import numpy as np
from scipy.signal import detrend
from statsmodels.tsa.seasonal import MSTL, STL

from worker.domain import SeriesStats

MONTHLY_BAND_HOURS = (600.0, 840.0)
MONTHLY_POWER_RATIO_MIN = 4.0  # band PSD / background median PSD (Hann-windowed periodogram)
_STL_FAST = {"seasonal_jump": 4, "trend_jump": 4, "low_pass_jump": 4}  # interpolated LOESS: ~4x faster
MIN_POINTS_FOR_STL = 48  # two full daily cycles
MIN_HOURS_FOR_MONTHLY = 45 * 24
MAX_SPIKE_CLUSTER_HOURS = 72  # a "spike" is a short burst; longer plateaus are regime changes
MAX_SPIKE_MARKERS = 60
P999_OVER_P50_MIN = 4.0
P999_PERCENT_MIN = 50.0


def _utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


def _empty(metric: str) -> SeriesStats:
    return SeriesStats(
        metric=metric, window_days=0.0, n_points=0, mean=0.0, p50=0.0, p95=0.0, p99=0.0, p999=0.0,
        max=0.0, min=0.0,
    )


def clean_arrays(
    timestamps: Sequence[datetime], values: Sequence[float] | np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Return (epoch seconds, values) sorted ascending with NaN/inf rows removed."""
    n = min(len(timestamps), len(values))
    if n == 0:
        return np.empty(0), np.empty(0)
    t = np.fromiter((_utc(timestamps[i]).timestamp() for i in range(n)), dtype=float, count=n)
    v = np.asarray(values[:n], dtype=float)
    ok = np.isfinite(v) & np.isfinite(t)
    t, v = t[ok], v[ok]
    order = np.argsort(t, kind="stable")
    return t[order], v[order]


def regularize(t: np.ndarray, v: np.ndarray, step_s: float) -> np.ndarray:
    """Bucket-mean onto a regular grid of ``step_s`` seconds, linearly interpolating gaps."""
    if t.size == 0:
        return np.empty(0)
    idx = np.floor((t - t[0]) / step_s + 1e-9).astype(int)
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
    return out


def _step_seconds(t: np.ndarray) -> float:
    if t.size < 2:
        return 3600.0
    diffs = np.diff(t)
    diffs = diffs[diffs > 0]
    if diffs.size == 0:
        return 3600.0
    return float(np.median(diffs))


def seasonal_strength(component: np.ndarray, resid: np.ndarray) -> float:
    """Hyndman seasonal strength in [0, 1]; 0 for degenerate (constant) inputs."""
    total = float(np.var(component + resid))
    if not math.isfinite(total) or total <= 1e-12:
        return 0.0
    return float(min(1.0, max(0.0, 1.0 - float(np.var(resid)) / total)))


def _decompose(y: np.ndarray, step_h: float) -> tuple[float | None, float | None]:
    """(daily strength, weekly strength); ``None`` when the series is too short/irregular."""
    per_day = 24.0 / step_h
    if per_day < 2 or abs(per_day - round(per_day)) > 1e-9:
        return None, None
    p_day = round(per_day)
    n = y.size
    if n < 2 * p_day:
        return None, None
    if float(np.ptp(y)) <= 1e-12:
        return 0.0, (0.0 if n >= 14 * p_day else None)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            if n >= 14 * p_day:
                res = MSTL(y, periods=(p_day, 7 * p_day), iterate=1, stl_kwargs=_STL_FAST).fit()
                seas = np.asarray(res.seasonal)
                resid = np.asarray(res.resid)
                return (
                    seasonal_strength(seas[:, 0], resid),
                    seasonal_strength(seas[:, 1], resid),
                )
            res_s = STL(y, period=p_day, robust=False).fit()
            return seasonal_strength(np.asarray(res_s.seasonal), np.asarray(res_s.resid)), None
    except (ValueError, np.linalg.LinAlgError):  # pragma: no cover - statsmodels edge cases
        return None, None


def _spike_clusters(
    t: np.ndarray, v: np.ndarray, p50: float, vmax: float
) -> list[tuple[float, int]]:
    """Bursts well above the median: ``[(start_epoch, n_points), ...]`` per cluster."""
    if v.size < 3 or vmax - p50 <= 1e-9:
        return []
    mad = float(np.median(np.abs(v - np.median(v)))) * 1.4826
    thr = max(p50 + 6.0 * mad, p50 + 0.4 * (vmax - p50))
    if vmax <= thr:
        return []
    above = v > thr
    clusters: list[tuple[float, int]] = []
    i, n = 0, v.size
    while i < n:
        if above[i]:
            j = i
            while j + 1 < n and above[j + 1]:
                j += 1
            clusters.append((float(t[i]), j - i + 1))
            i = j + 1
        else:
            i += 1
    return clusters


def _recurs_same_day_of_month(starts: list[datetime]) -> bool:
    """True when a spike day-of-month (+-1 day) shows up in >= 2 distinct calendar months."""
    months_by_day: dict[int, set[tuple[int, int]]] = {}
    for ts in starts:
        months_by_day.setdefault(ts.day, set()).add((ts.year, ts.month))
    for d in months_by_day:
        seen: set[tuple[int, int]] = set()
        for dd in (d - 1, d, d + 1):
            seen |= months_by_day.get(dd, set())
        if len(seen) >= 2:
            return True
    return False


def _fft_profile(y: np.ndarray, step_h: float) -> tuple[float | None, list[float]]:
    """(monthly band power ratio, top-3 dominant periods in hours)."""
    n = y.size
    if n < 4 or float(np.ptp(y)) <= 1e-12:
        return None, []
    d = detrend(y, type="linear") * np.hanning(n)
    power = np.abs(np.fft.rfft(d)) ** 2
    freqs = np.fft.rfftfreq(n, d=step_h)  # cycles / hour
    power[0] = 0.0
    periods = np.full(freqs.shape, np.inf)
    periods[1:] = 1.0 / freqs[1:]
    valid = (periods <= n * step_h / 2.0) & (periods >= 2 * step_h)
    dominant: list[float] = []
    if valid.any():
        idx = np.flatnonzero(valid)
        top = idx[np.argsort(power[idx])[::-1][:3]]
        dominant = [round(float(periods[i]), 1) for i in top if power[i] > 0]
    ratio: float | None = None
    if n * step_h >= MIN_HOURS_FOR_MONTHLY:
        lo, hi = MONTHLY_BAND_HOURS
        band = (periods >= lo) & (periods <= hi)
        if not band.any():  # coarse resolution: take the single nearest bin to 720 h
            band = np.zeros_like(valid)
            band[int(np.argmin(np.abs(periods - 720.0)))] = True
        bg = valid & (periods < lo) & (periods >= 30.0)
        if bg.any():
            background = float(np.median(power[bg]))
            peak = float(np.max(power[band]))
            if background > 1e-18:
                ratio = peak / background
            elif peak > 0:
                ratio = float("inf")
    return ratio, dominant


def analyze_series(
    metric: str,
    timestamps: Sequence[datetime],
    values: Sequence[float],
    *,
    percent_metric: bool = True,
) -> SeriesStats:
    """Compute :class:`SeriesStats` for one metric (robust to NaN, short and constant series)."""
    t, v = clean_arrays(timestamps, values)
    if v.size == 0:
        return _empty(metric)
    p50, p95, p99, p999 = (float(x) for x in np.percentile(v, [50, 95, 99, 99.9]))
    step_s = _step_seconds(t)
    window_days = float((t[-1] - t[0] + step_s) / 86400.0) if v.size > 1 else step_s / 86400.0

    if percent_metric:
        periodic = p999 > P999_PERCENT_MIN and p999 / max(p50, 1e-9) > P999_OVER_P50_MIN
    else:
        periodic = p50 > 0 and p999 / p50 > P999_OVER_P50_MIN

    step_h = step_s / 3600.0
    daily: float | None = None
    weekly: float | None = None
    ratio: float | None = None
    dominant: list[float] = []
    monthly = False
    spikes: list[datetime] = []
    if v.size >= MIN_POINTS_FOR_STL and 0 < step_h <= 24:
        y = regularize(t, v, step_s)
        daily, weekly = _decompose(y, step_h)
        ratio, dominant = _fft_profile(y, step_h)
        clusters = [
            c
            for c in _spike_clusters(t, v, p50, float(v.max()))
            if c[1] * step_h <= MAX_SPIKE_CLUSTER_HOURS
        ]
        starts = [datetime.fromtimestamp(c[0], UTC) for c in clusters]
        recurs = _recurs_same_day_of_month(starts)
        monthly = bool(ratio is not None and ratio >= MONTHLY_POWER_RATIO_MIN and recurs)
        if periodic or monthly:
            spikes = starts[:MAX_SPIKE_MARKERS]
    return SeriesStats(
        metric=metric,
        window_days=round(window_days, 3),
        n_points=int(v.size),
        mean=float(v.mean()),
        p50=p50,
        p95=p95,
        p99=p99,
        p999=p999,
        max=float(v.max()),
        min=float(v.min()),
        has_periodic_spikes=bool(periodic),
        daily_seasonal_strength=None if daily is None else round(daily, 4),
        weekly_seasonal_strength=None if weekly is None else round(weekly, 4),
        monthly_cycle_detected=monthly,
        monthly_cycle_power_ratio=None if ratio is None or math.isinf(ratio) else round(ratio, 3),
        dominant_periods_hours=dominant,
        spike_timestamps=spikes,
    )


def daily_buckets(
    timestamps: Sequence[datetime], values: Sequence[float] | np.ndarray, *, how: str = "mean"
) -> tuple[list[datetime], np.ndarray]:
    """Aggregate to UTC calendar days (``mean`` | ``max`` | ``sum``); returns (day starts, values)."""
    t, v = clean_arrays(timestamps, values)
    if v.size == 0:
        return [], np.empty(0)
    day = np.floor(t / 86400.0).astype(int)
    uniq, inv = np.unique(day, return_inverse=True)
    inv = inv.reshape(-1)
    out = np.zeros(uniq.size)
    if how == "sum":
        np.add.at(out, inv, v)
    elif how == "max":
        out[:] = -np.inf
        np.maximum.at(out, inv, v)
    else:
        np.add.at(out, inv, v)
        out = out / np.bincount(inv)
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    return [epoch + timedelta(days=int(d)) for d in uniq], out
