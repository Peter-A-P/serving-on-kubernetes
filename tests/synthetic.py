"""Synthetic arrivals shared by the tests: a daily cycle drawn as an inhomogeneous Poisson
process, so the window rules and the extract are exercised on something shaped like the trace
without downloading it."""

from __future__ import annotations

import numpy as np

from ballast.trace.fetch import Arrivals, from_arrays

ORIGIN = 1_715_299_200_000_000  # 2024-05-10T00:00:00Z


def diurnal(days: int = 3, seed: int = 3) -> Arrivals:
    """A smooth daily cycle from about 0.04/s at night to 1.2/s at the peak (a fiftieth of
    the real trace's, to keep the test fast), drawn as an inhomogeneous Poisson process so
    that rates climb within an hour as they do in the trace."""
    rng = np.random.Generator(np.random.PCG64(seed))
    peak = 1.2
    span_s = 24 * 3600 * days
    t = np.sort(rng.uniform(0, span_s, size=rng.poisson(peak * span_s)))
    hour_of_day = (t / 3600) % 24
    rate = 0.04 + (peak - 0.04) * np.clip(np.sin(np.pi * (hour_of_day - 6) / 16), 0, None) ** 2
    keep = rng.random(t.shape[0]) < rate / peak
    return from_arrays("synthetic", (ORIGIN + t[keep] * 1e6).astype(np.int64))
