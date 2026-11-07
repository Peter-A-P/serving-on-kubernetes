"""Thinning keeps the burst shape and the expected share, reproducibly (PLAN.md 4, tests)."""

from __future__ import annotations

import numpy as np
import pytest
from numpy.typing import NDArray

from ballast.trace.thin import shape, thin


def burst_train(seed: int = 7) -> NDArray[np.float64]:
    """A piecewise-constant-rate Poisson process: two hours of 5-minute segments whose rates
    jump between a lull of 2/s and bursts of 60/s, the shape the scaler has to answer."""
    rng = np.random.Generator(np.random.PCG64(seed))
    rates = rng.choice([2.0, 10.0, 25.0, 60.0], size=24, p=[0.4, 0.3, 0.2, 0.1])
    out: list[NDArray[np.float64]] = []
    for k, rate in enumerate(rates):
        n = rng.poisson(rate * 300)
        out.append(np.sort(k * 300 + rng.uniform(0, 300, size=n)))
    return np.concatenate(out)


def test_same_seed_same_draw_and_nested_levels() -> None:
    a = thin(10_000, 0.2, seed=1)
    b = thin(10_000, 0.2, seed=1)
    assert np.array_equal(a.kept, b.kept)
    # A thinner replay at the same seed keeps a subset of a thicker one: the break-even
    # curve's levels are paired by construction.
    c = thin(10_000, 0.05, seed=1)
    assert set(c.kept.tolist()) <= set(a.kept.tolist())
    assert not np.array_equal(thin(10_000, 0.2, seed=2).kept, a.kept)


@pytest.mark.parametrize("p", [0.0, -0.1, 1.5])
def test_refuses_impossible_p(p: float) -> None:
    with pytest.raises(ValueError):
        thin(10, p, seed=0)


def test_keeps_share_gap_shape_and_burst_profile() -> None:
    t = burst_train()
    report = shape(t, t[thin(t.shape[0], 0.1, seed=11).kept], 0.1, bin_seconds=60)
    assert abs(report.share_z) < 4
    # Rescaled gaps of a thinned Poisson process are the original's gaps.
    assert report.gap_ks < 0.03
    # The minute-binned rate, divided by p, follows the original's rises and falls.
    assert report.rate_correlation > 0.95
    assert report.peak_to_mean_thinned == pytest.approx(report.peak_to_mean_original, rel=0.15)


def test_shape_check_catches_time_compression() -> None:
    """Compressing time (replaying faster) instead of thinning changes the gaps: the check
    must see it, or it is not checking anything."""
    t = burst_train()
    kept = t[thin(t.shape[0], 0.1, seed=11).kept]
    honest = shape(t, kept, 0.1, bin_seconds=60)
    compressed = shape(t, kept / 3, 0.1, bin_seconds=60)
    assert honest.gap_ks < 0.03 and honest.rate_correlation > 0.95
    assert compressed.gap_ks > 0.3
    assert compressed.rate_correlation < 0.5
