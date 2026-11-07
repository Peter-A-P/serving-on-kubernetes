"""Bernoulli thinning: each arrival kept with probability p, time never compressed.

The trace's busiest hour arrives at over 80 requests a second, far above what three L4s
serve on 2 to 6 thousand token prompts. Keeping each arrival independently with probability
p scales the mean rate by p and leaves the timing of the rest alone: the hour still rises
and falls when it did, and a burst is still a burst, p times as tall.

What thinning keeps, and what it does not, stated so the README can say it:

- **Kept**: the rate profile at time scales long against the thinned gap (a minute-binned
  rate divided by p is the original's, up to Poisson noise), so the daily rise, the ramps
  and the minute-scale bursts the scaler has to answer.
- **Kept exactly, for a Poisson process**: the gap distribution after rescaling by p. A
  thinned Poisson process of rate r is a Poisson process of rate p*r, and that is what the
  synthetic test checks (two-sample KS on rescaled gaps).
- **Not kept**: clustering at the scale of the original gaps. Thinning any point process
  drives it towards Poisson; sub-second clumps of the original are mostly broken up. The
  shape report measures both, so the loss is a number rather than a footnote.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy import stats


@dataclass(frozen=True)
class Thinned:
    """Which arrivals were kept, and the two numbers that produced the choice."""

    p: float
    seed: int
    #: Indices into the original arrivals, ascending.
    kept: NDArray[np.int64]


def thin(n: int, p: float, seed: int) -> Thinned:
    """Keep each of `n` arrivals with probability `p`, reproducibly from `seed`."""
    if not 0.0 < p <= 1.0:
        raise ValueError(f"thinning probability must be in (0, 1], got {p}")
    if n < 0:
        raise ValueError("n must be non-negative")
    draws = np.random.Generator(np.random.PCG64(seed)).random(n)
    return Thinned(p=p, seed=seed, kept=np.flatnonzero(draws < p).astype(np.int64))


@dataclass(frozen=True)
class ShapeReport:
    """How closely a thinned trace keeps the original's shape."""

    p: float
    n_original: int
    n_kept: int
    #: Kept share minus p, in units of its binomial standard error.
    share_z: float
    #: Two-sample KS between original gaps and thinned gaps times p.
    gap_ks: float
    gap_ks_pvalue: float
    #: Pearson correlation between binned original counts and binned thinned counts / p.
    bin_seconds: float
    rate_correlation: float
    #: Peak-to-mean of the binned rate, original and thinned.
    peak_to_mean_original: float
    peak_to_mean_thinned: float


def _binned(t_s: NDArray[np.float64], start: float, end: float, width: float) -> NDArray[np.int64]:
    edges = np.arange(start, end + width, width)
    counts, _ = np.histogram(t_s, bins=edges)
    return counts.astype(np.int64)


def shape(
    t_s: NDArray[np.float64],
    kept_s: NDArray[np.float64],
    p: float,
    *,
    bin_seconds: float = 60.0,
    max_gaps: int = 200_000,
    seed: int = 0,
) -> ShapeReport:
    """Measure how closely `kept_s` keeps the shape of `t_s` at thinning `p`.

    Both are sorted seconds. Normally `kept_s` is `t_s[thin(...).kept]`; it is a separate
    argument so the check can be shown a replay that was not thinned honestly (compressed in
    time, say) and be seen to refuse it.

    The KS test is on at most `max_gaps` gaps from each side, drawn reproducibly, because a
    KS test on millions of gaps rejects any difference at all, including ones no scaler
    could ever see; the statistic is reported beside its p-value for that reason.
    """
    n = int(t_s.shape[0])
    kept = kept_s
    k = int(kept.shape[0])
    if n < 2 or k < 2:
        raise ValueError("need at least two arrivals on each side to measure gaps")
    se = np.sqrt(n * p * (1 - p)) if p < 1 else 1.0
    share_z = (k - n * p) / se if se > 0 else 0.0

    rng = np.random.Generator(np.random.PCG64(seed))
    gaps_o = np.diff(t_s)
    gaps_t = np.diff(kept) * p
    if gaps_o.shape[0] > max_gaps:
        gaps_o = rng.choice(gaps_o, size=max_gaps, replace=False)
    if gaps_t.shape[0] > max_gaps:
        gaps_t = rng.choice(gaps_t, size=max_gaps, replace=False)
    ks = stats.ks_2samp(gaps_o, gaps_t)

    start, end = float(t_s[0]), float(t_s[-1])
    co = _binned(t_s, start, end, bin_seconds).astype(np.float64)
    ct = _binned(kept, start, end, bin_seconds).astype(np.float64) / p
    corr = float(np.corrcoef(co, ct)[0, 1]) if co.std() > 0 and ct.std() > 0 else 1.0
    return ShapeReport(
        p=p,
        n_original=n,
        n_kept=k,
        share_z=float(share_z),
        gap_ks=float(ks.statistic),
        gap_ks_pvalue=float(ks.pvalue),
        bin_seconds=bin_seconds,
        rate_correlation=corr,
        peak_to_mean_original=float(co.max() / co.mean()),
        peak_to_mean_thinned=float(ct.max() / ct.mean()),
    )
