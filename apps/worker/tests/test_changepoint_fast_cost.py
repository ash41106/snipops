"""The fast rbf cost must give exactly the breakpoints of ruptures' reference implementation."""

from __future__ import annotations

import numpy as np
import pytest
import ruptures as rpt
from worker.ml.changepoint import FastCostRbf


def _signals() -> list[np.ndarray]:
    rng = np.random.default_rng(7)
    out = []
    for _ in range(40):
        n = int(rng.integers(16, 361))
        x = rng.normal(0, 1, n)
        for cut in sorted(rng.integers(4, n - 4, size=int(rng.integers(0, 4)))):
            x[cut:] += rng.normal(0, 3)
        x += 0.8 * np.sin(np.arange(n) * 2 * np.pi / 4)  # daily cycle at 6-hour buckets
        out.append(x)
    plateau = np.r_[np.full(180, 45.0), np.full(180, 1.0)] + rng.normal(0, 0.5, 360)
    out += [plateau, np.full(64, 3.0) + rng.normal(0, 1e-6, 64)]
    return [((s - s.mean()) / max(s.std(), 1e-9)).reshape(-1, 1) for s in out]


@pytest.mark.parametrize("pen", [3.0, 10.0])
def test_matches_reference(pen: float) -> None:
    for z in _signals():
        reference = rpt.Pelt(model="rbf", min_size=4, jump=1).fit(z).predict(pen=pen)
        fast = rpt.Pelt(custom_cost=FastCostRbf(), min_size=4, jump=1).fit(z).predict(pen=pen)
        assert fast == reference


def test_segment_costs_match() -> None:
    z = _signals()[0]
    ref, fast = rpt.costs.CostRbf().fit(z), FastCostRbf().fit(z)
    for start, end in [(0, 4), (3, 17), (0, len(z)), (5, len(z) - 1)]:
        assert fast.error(start, end) == pytest.approx(ref.error(start, end), rel=1e-9, abs=1e-9)
