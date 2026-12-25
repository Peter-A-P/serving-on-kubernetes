"""The break-even traffic (PLAN.md section 1): above what arrival rate the cluster that scales
itself (C) returns a correct answer for less than one machine left on (A).

Read from the same committed replays as the headline (`results/replays/`), on the busiest
hour only, where the thinning p scales the mean rate and holds the shape. At each level both
configurations have run, the cost per 1,000 correct of C over that of A is a ratio; the curve
is that ratio against the arrival rate, joined by straight lines on log-log axes (cost per
answer on fixed machines falls as one over the rate, which is a straight line there). The
crossing is the rate above which C stays the cheaper, up to the highest level run. It is never
extrapolated: with A cheaper at the highest level there is no crossing in the range, and the
table says that rather than a number.

Intervals are a paired block bootstrap over the hour's twelve five-minute windows: one draw
of windows is applied to both configurations and every level, because they replay the same
minutes of the same trace. What each run was billed is held fixed, as in the headline.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

import numpy as np

from ballast.headline import BLOCK_S, TARGET_S, WINDOW_S

WINDOW = "busiest"
ONE, CLUSTER = "A", "C"
#: Two points make a line; with fewer the crossing is not looked for.
MIN_LEVELS = 2
N_BLOCKS = int(WINDOW_S // BLOCK_S)

Interval = tuple[float, float, float]


@dataclass(frozen=True)
class Side:
    """One configuration at one level, its runs pooled: counts per five-minute window."""

    runs: int
    usd: float
    sent: np.ndarray
    correct: np.ndarray
    inside: np.ndarray

    def per_1000(self, draw: np.ndarray) -> float:
        right = float(self.correct[draw].sum())
        return 1000 * self.usd / right if right else math.inf

    def share_inside(self, draw: np.ndarray) -> float:
        return float(self.inside[draw].sum() / self.sent[draw].sum())


@dataclass(frozen=True)
class Level:
    p: float
    #: Mean arrivals a second over the hour; the same for both sides, which replay the same ones.
    rate: float
    one: Side | None
    cluster: Side | None


def _side(records: Sequence[Mapping[str, Any]]) -> Side:
    counts = np.zeros((3, N_BLOCKS))
    for r in records:
        for t, latency, ok, *_ in r["outcomes"]:
            b = min(int(t // BLOCK_S), N_BLOCKS - 1)
            counts[:, b] += (1, ok, latency is not None and latency <= TARGET_S)
    usd = sum(float(r["cost"]["usd"]) for r in records)
    return Side(len(records), usd, counts[0], counts[1], counts[2])


def levels(records: Sequence[Mapping[str, Any]]) -> list[Level]:
    """The busiest hour's levels A or C has run, highest rate first."""
    mine = [r for r in records if r["window"] == WINDOW and r["configuration"] in (ONE, CLUSTER)]
    out = []
    for p in sorted({float(r["p"]) for r in mine}, reverse=True):
        here = [r for r in mine if float(r["p"]) == p]
        sent = {(int(r["requests"]), int(r["seed"])) for r in here}
        if len(sent) != 1:
            raise ValueError(
                f"the runs at p {p:g} did not replay the same arrivals: {sorted(sent)}"
            )
        sides = {c: [r for r in here if r["configuration"] == c] for c in (ONE, CLUSTER)}
        out.append(
            Level(
                p=p,
                rate=next(iter(sent))[0] / WINDOW_S,
                one=_side(sides[ONE]) if sides[ONE] else None,
                cluster=_side(sides[CLUSTER]) if sides[CLUSTER] else None,
            )
        )
    return out


def crossing(rates: Sequence[float], ratios: Sequence[float]) -> float:
    """The rate above which C is the cheaper up to the highest rate given; `ratios` are C's cost
    over A's. inf: A is still the cheaper at the highest. 0: C is the cheaper at every rate."""
    points = sorted(zip(rates, ratios, strict=True), reverse=True)
    if points[0][1] >= 1:
        return math.inf
    for (hi, below), (lo, above) in pairwise(points):
        if above >= 1:
            if math.isinf(above):
                return hi
            share = math.log(above) / (math.log(above) - math.log(below))
            return math.exp(math.log(lo) + share * (math.log(hi) - math.log(lo)))
    return 0.0


@dataclass(frozen=True)
class Fit:
    levels: list[Level]
    #: Per level, by p: A's and C's cost per 1,000 correct and share inside, and C over A.
    one: dict[float, tuple[Interval, Interval]]
    cluster: dict[float, tuple[Interval, Interval]]
    ratio: dict[float, Interval]
    #: None while fewer than MIN_LEVELS levels have both sides.
    crossing: Interval | None
    #: The share of bootstrap draws in which C is the cheaper at the highest paired level.
    cluster_wins_at_top: float | None


def fit(records: Sequence[Mapping[str, Any]], *, reps: int = 2000, seed: int = 0) -> Fit:
    lv = levels(records)
    rng = np.random.default_rng(seed)
    # The first draw is the hour as it was: the point estimate.
    draws = [np.arange(N_BLOCKS), *rng.integers(0, N_BLOCKS, (reps, N_BLOCKS))]

    def interval(values: Sequence[float]) -> Interval:
        boots = np.array(values[1:])
        lo = float(np.quantile(boots, 0.025, method="lower"))
        hi = float(np.quantile(boots, 0.975, method="higher"))
        return float(values[0]), lo, hi

    def both(side: Side) -> tuple[Interval, Interval]:
        return (
            interval([side.per_1000(d) for d in draws]),
            interval([side.share_inside(d) for d in draws]),
        )

    ratios = {
        x.p: [x.cluster.per_1000(d) / x.one.per_1000(d) for d in draws]
        for x in lv
        if x.one is not None and x.cluster is not None
    }
    paired = [x for x in lv if x.p in ratios]
    cross = None
    if len(paired) >= MIN_LEVELS:
        rates = [x.rate for x in paired]
        cross = interval(
            [crossing(rates, [ratios[x.p][i] for x in paired]) for i in range(len(draws))]
        )
    return Fit(
        levels=lv,
        one={x.p: both(x.one) for x in lv if x.one is not None},
        cluster={x.p: both(x.cluster) for x in lv if x.cluster is not None},
        ratio={p: interval(v) for p, v in ratios.items()},
        crossing=cross,
        cluster_wins_at_top=(
            float(np.mean(np.array(ratios[paired[0].p][1:]) < 1)) if paired else None
        ),
    )


def _rate(x: float, top: float, bottom: float) -> str:
    if math.isinf(x):
        return f"above {top:.2f}"
    return f"below {bottom:.2f}" if x == 0 else f"{x:.2f}"


def verdict(f: Fit) -> str:
    """The crossing in words, claiming only what was run."""
    paired = [x for x in f.levels if x.p in f.ratio]
    if f.crossing is None:
        missing = [
            f"{name} at p {x.p:g}"
            for x in f.levels
            for name, side in ((ONE, x.one), (CLUSTER, x.cluster))
            if side is None
        ]
        return (
            f"**Crossing:** not yet known; it needs both configurations at {MIN_LEVELS} levels or "
            f"more, and {len(paired)} has both. Still to run: {', '.join(missing) or 'more levels'}."
        )
    top, bottom = paired[0].rate, paired[-1].rate
    point, lo, hi = f.crossing
    if math.isinf(point) and math.isinf(lo):
        cheaper = all(f.ratio[x.p][1] > 1 for x in paired)
        everywhere = "at every level both have run" if cheaper else "at the highest level run"
        return (
            f"**Crossing:** none between {bottom:.2f} and {top:.2f} requests a second. One "
            f"machine left on is the cheaper per correct answer {everywhere}, and in "
            f"{100 * (1 - (f.cluster_wins_at_top or 0)):.0f}% of bootstrap draws at the highest; "
            f"nothing is claimed above it."
        )
    if point == 0 and hi == 0:
        return (
            f"**Crossing:** none between {bottom:.2f} and {top:.2f} requests a second. The "
            f"cluster is the cheaper per correct answer at every level run; nothing is claimed "
            f"below the lowest."
        )
    return (
        f"**Crossing:** the cluster is the cheaper per correct answer above "
        f"{_rate(point, top, bottom)} requests a second "
        f"[{_rate(lo, top, bottom)}, {_rate(hi, top, bottom)}]."
    )


def _ci(t: Interval, d: int, k: float = 1) -> str:
    return " ".join(
        (f"{k * t[0]:.{d}f}", f"[{k * t[1]:.{d}f}, {k * t[2]:.{d}f}]"),
    )


def table(records: Sequence[Mapping[str, Any]]) -> str:
    """The break-even table, its caption first and the crossing after it."""
    f = fit(records)
    if not f.levels:
        raise ValueError(f"no replay of {ONE} or {CLUSTER} on the {WINDOW} hour to report")
    used = [r for r in records if r["window"] == WINDOW and r["configuration"] in (ONE, CLUSTER)]
    machines = sorted({t for r in used for t in r["instance_types"]})
    regions = sorted({str(r["region"]) for r in used})
    dates = sorted(str(r["started_at_utc"])[:10] for r in used)
    priced = sorted({str(r["prices_read_on"]) for r in used})
    lines = [
        f"**When one machine beats the cluster.** One machine left on (A) against replicas and "
        f"nodes scaled on the queue (C), on the {WINDOW} hour of the Azure trace thinned to each "
        f"p, which scales the mean rate and keeps the hour's shape; 06's 2B extractor on "
        f"{', '.join(machines)} in {', '.join(regions)}, {dates[0]} to {dates[-1]}, prices of "
        f"{', '.join(priced)}. C over A is the ratio of the two costs per 1,000 correct: above 1, "
        f"one machine is the cheaper. Point and 95% interval from a paired block bootstrap over "
        f"five-minute windows (repeats share a draw, so a little wider than the headline's), which holds each hour's bill fixed and so does not carry how much "
        f"it moves between runs. Inside target is the share answered within {TARGET_S} s. "
        f"Generated by `ballast report` from results/replays/.",
        "",
        "| p | Requests a second | Runs, A and C | A: per 1,000 correct (US$) "
        "| C: per 1,000 correct (US$) | C over A | A: inside target | C: inside target |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for x in f.levels:
        a, c, ratio = f.one.get(x.p), f.cluster.get(x.p), f.ratio.get(x.p)
        lines.append(
            f"| {x.p:g} | {x.rate:.2f} | {x.one.runs if x.one else 0} and "
            f"{x.cluster.runs if x.cluster else 0} | "
            f"{_ci(a[0], 2) if a else 'not run'} | {_ci(c[0], 2) if c else 'not run'} | "
            f"{_ci(ratio, 2) if ratio else ''} | "
            f"{_ci(a[1], 0, 100) + '%' if a else 'not run'} | "
            f"{_ci(c[1], 0, 100) + '%' if c else 'not run'} |"
        )
    return "\n".join([*lines, "", verdict(f)])
