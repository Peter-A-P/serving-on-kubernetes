"""The threshold search: every candidate on every tuning hour, in simulation, and the rule that picks
one (PLAN.md 2.6, amended 2026-12-03).

The rule, fixed before the search ran: a candidate **meets the goal** if its p95 send-to-last-
token latency is within `GOAL_S` on every tuning hour, failed requests counted as never
finishing. Among those that meet it, the one with the fewest replica-hours over the three hours
wins; ties go to the higher running threshold (fewer scale events). If none meets it, the one
with the smallest worst excess over the goal wins, then the fewest replica-hours. The search is
run at the slower cold start of the two it is given, so the thresholds do not rely on a cache
the measured run might not have.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from ballast.trace import extract, thin
from ballast.trace import windows as trace_windows
from ballast.tune.sim import Scaler, Server, simulate

#: 1.25 times the L4's unloaded p95 (5.7 s), PLAN.md 2.6 amended 2026-12-03.
GOAL_S = 7.1
#: The tuning hours' thinning: the busiest tuning hour's mean (82.8/s) times p is about what
#: three L4s serve within the goal (about 0.9/s each in simulation).
P = 0.03
SEED = 20261107


@dataclass(frozen=True)
class Outcome:
    window: str
    startup_s: float
    requests: int
    failed: int
    p50_s: float
    p95_s: float
    replica_hours: float
    max_replicas: int


@dataclass(frozen=True)
class Candidate:
    running_threshold: float
    waiting_threshold: float
    scale_up_pods: int
    scale_down_stabilization_s: float

    def scaler(self) -> Scaler:
        return Scaler(
            running_threshold=self.running_threshold,
            waiting_threshold=self.waiting_threshold,
            scale_up_pods=self.scale_up_pods,
            scale_down_stabilization_s=self.scale_down_stabilization_s,
        )


GRID = [
    Candidate(r, w, u, d)
    for r, w, u, d in itertools.product(
        (2, 3, 4, 5, 6, 8, 10, 12), (1, 4), (1, 2), (300, 900, 1800)
    )
]


def tuning_arrivals(
    windows_path: Path, arrivals_path: Path, *, p: float = P, seed: int = SEED
) -> dict[str, NDArray[np.float64]]:
    """The tuning hours, thinned, as send times in seconds from each hour's start."""
    tune = trace_windows.read(windows_path)
    trace_windows.refuse_sealed(tune.windows, trace_windows.read(Path("seal/windows.json")))
    arrivals = extract.read(arrivals_path, tune)
    out: dict[str, NDArray[np.float64]] = {}
    for w in tune.windows:
        inside = arrivals.between(w.start_us, w.end_us)
        out[w.name] = inside.seconds(w.start_us)[thin.thin(len(inside), p, seed).kept]
    return out


def evaluate(
    candidate: Candidate, hours: dict[str, NDArray[np.float64]], startup_s: float
) -> list[Outcome]:
    out = []
    for name, t in hours.items():
        r = simulate(t, Server(startup_s=startup_s), candidate.scaler())
        out.append(
            Outcome(
                window=name,
                startup_s=startup_s,
                requests=int(t.shape[0]),
                failed=r.failed,
                p50_s=round(r.p(50), 3),
                p95_s=round(r.p(95), 3),
                replica_hours=round(r.replica_seconds / 3600, 4),
                max_replicas=r.max_replicas_seen,
            )
        )
    return out


def choose(results: Sequence[tuple[Candidate, Sequence[Outcome]]]) -> Candidate:
    """The rule in the module docstring."""

    def key(item: tuple[Candidate, Sequence[Outcome]]) -> tuple[float, float, float]:
        c, outcomes = item
        excess = max(max(o.p95_s - GOAL_S, 0.0) for o in outcomes)
        cost = sum(o.replica_hours for o in outcomes)
        return (excess, cost, -c.running_threshold)

    return min(results, key=key)[0]


def search(
    hours: dict[str, NDArray[np.float64]],
    startups: Iterable[float],
    grid: Sequence[Candidate] = GRID,
) -> dict[str, object]:
    startups = sorted(startups)
    table: list[dict[str, object]] = []
    at_slowest: list[tuple[Candidate, list[Outcome]]] = []
    for c in grid:
        for s in startups:
            outcomes = evaluate(c, hours, s)
            table.extend({**asdict(c), **asdict(o)} for o in outcomes)
            if s == startups[-1]:
                at_slowest.append((c, outcomes))
    best = choose(at_slowest)
    return {
        "goal_p95_s": GOAL_S,
        "p": P,
        "seed": SEED,
        "startups_s": startups,
        "chosen": asdict(best),
        "rows": table,
    }


def write(result: dict[str, object], path: Path) -> None:
    path.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
