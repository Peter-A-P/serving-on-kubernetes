"""The headline: what a correct answer costs under real traffic, by configuration and window.

`extract` reduces one measured replay (its run.json, result.json, records.jsonl and the node
ledger, nodes.jsonl) to a record in `results/replays/<run>.json`: the window's billed cost
(ballast/cost.py) and one row per request (when it was due, its latency, whether every field
was right, the fifteen fields as a mask), graded by 06's grader (ballast/requests/grade.py).
The records are committed; the answers stay in the results bucket and the run's artifact.

`table` renders the README's table from them. A row is a configuration on a window; repeats
of it are pooled. Intervals are a block bootstrap over five-minute windows of the replay,
because requests close in time share a queue and are not independent: the cost of each run is
what was billed, fixed, and what is resampled is which answers came back correct and how long
they took. A failed request is wrong and never finished (its latency is infinite).
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from smallprint.data.build import SplitItem

from ballast import cost
from ballast.replay.client import RequestRecord
from ballast.requests import grade

#: 06's API p99, the target every configuration is read against (PLAN.md 2.6, amended 2026-12-03).
TARGET_S = 4.95
BLOCK_S = 300.0
WINDOW_S = 3600.0
CONFIGURATIONS = {
    "A": "A, one machine left on",
    "B": "B, three fixed replicas",
    "C": "C, replicas and nodes scaled on the queue",
    "D": "D, C with scale-to-zero",
}
WINDOWS = ("busiest", "ramp", "quiet")


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def extract(run: Path, prices: cost.Prices, items: Sequence[SplitItem]) -> dict[str, Any]:
    """One measured replay, graded and costed."""
    header = _json(run / "run.json")
    if header["environment"] != "measured":
        raise ValueError(f"{run.name} is a {header['environment']} run; only measured runs count")
    result = _json(run / "result.json")
    records = [
        RequestRecord.model_validate_json(line)
        for line in (run / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    if len(records) != header["requests"]:
        raise ValueError(f"{run.name}: {len(records)} records for {header['requests']} requests")
    outcomes = grade.grade(records, items)
    start = dt.datetime.fromisoformat(result["started_at_utc"])
    # Beside the records in S3; one level up in the workflow's artifact.
    ledger = run / "nodes.jsonl"
    if not ledger.is_file():
        ledger = run.parent / "nodes.jsonl"
    samples = cost.read_ledger(ledger)
    end = start + dt.timedelta(seconds=WINDOW_S)
    nodes = cost.spans(samples)
    if header["configuration"] == "A":
        # One machine left on pays for that machine, not for ones another configuration's
        # replay left idle in the same session (PLAN.md 2.6).
        held = cost.serving(samples, start=start, end=end)
        if not held:
            raise ValueError(f"{run.name}: no node in the ledger held a ready server")
        nodes = [n for n in nodes if n.name in held]
    billed = cost.billed(
        nodes,
        prices,
        configuration=header["configuration"],
        start=start,
        end=end,
    )
    gpu = sorted({n.instance_type for n in nodes if n.pool == cost.GPU_POOL})
    return {
        "run_id": header["run_id"],
        "configuration": header["configuration"],
        "window": header["window"],
        "p": header["p"],
        "seed": header["seed"],
        "seal_digest": header["seal_digest"],
        "started_at_utc": result["started_at_utc"],
        "region": prices.region,
        "instance_types": gpu,
        "requests": len(outcomes),
        "failed": sum(1 for o in outcomes if not o.ok),
        "max_send_lag_s": result["max_send_lag_s"],
        "peak_in_flight": result["peak_in_flight"],
        "pool_bound": result["pool_bound"],
        "cost": json.loads(billed.model_dump_json()),
        "prices_read_on": prices.read_on.isoformat(),
        # scheduled_s, latency_s (None: never finished), every field right, the field mask,
        # the filing, and the answer's hash (byte identity against the reference, PLAN.md 2.5)
        "outcomes": [
            [
                round(o.scheduled_s, 3),
                None if o.latency_s is None else round(o.latency_s, 3),
                int(o.correct),
                o.fields,
                o.filing_id,
                o.answer_sha,
            ]
            for o in outcomes
        ],
    }


def write(record: Mapping[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{record['run_id']}.json"
    path.write_text(json.dumps(record, separators=(",", ":")) + "\n", encoding="utf-8")
    return path


def read_all(out_dir: Path) -> list[dict[str, Any]]:
    return [_json(p) for p in sorted(out_dir.glob("*.json"))]


# --- The table -------------------------------------------------------------------------------


def _blocks(records: Sequence[Mapping[str, Any]]) -> list[np.ndarray]:
    """Every run's requests cut into five-minute blocks: rows of (latency or inf, correct)."""
    out = []
    for r in records:
        rows = np.array(
            [[math.inf if lat is None else lat, ok, t] for t, lat, ok, *_ in r["outcomes"]],
            dtype=np.float64,
        ).reshape(-1, 3)
        for b in range(int(WINDOW_S // BLOCK_S)):
            inside = (rows[:, 2] >= b * BLOCK_S) & (rows[:, 2] < (b + 1) * BLOCK_S)
            out.append(rows[inside, :2])
    return out


def _stats(rows: np.ndarray, usd: float) -> np.ndarray:
    lat, ok = rows[:, 0], rows[:, 1]
    n, correct = len(rows), float(ok.sum())
    p50, p95, p99 = np.quantile(lat, [0.5, 0.95, 0.99], method="higher") if n else [math.nan] * 3
    return np.array(
        [
            1000 * usd / correct if correct else math.inf,
            correct / n if n else math.nan,
            p50,
            p95,
            p99,
            float((lat <= TARGET_S).mean()) if n else math.nan,
        ]
    )


def cell_stats(
    records: Sequence[Mapping[str, Any]], *, reps: int = 2000, seed: int = 0
) -> list[tuple[float, float, float]]:
    """Point and 95% block-bootstrap interval for: US$ per 1,000 correct, share correct, p50,
    p95, p99 and share inside the target."""
    usd = sum(float(r["cost"]["usd"]) for r in records)
    blocks = _blocks(records)
    point = _stats(np.concatenate(blocks), usd)
    rng = np.random.default_rng(seed)
    boots = np.array(
        [
            _stats(
                np.concatenate([blocks[i] for i in rng.integers(0, len(blocks), len(blocks))]), usd
            )
            for _ in range(reps)
        ]
    )
    with np.errstate(invalid="ignore"):
        lo = np.quantile(boots, 0.025, axis=0, method="lower")
        hi = np.quantile(boots, 0.975, axis=0, method="higher")
    return [(float(a), float(b), float(c)) for a, b, c in zip(point, lo, hi, strict=True)]


def _n(x: float, d: int) -> str:
    return "inf" if math.isinf(x) else f"{x:.{d}f}"


def _ci(t: tuple[float, float, float], d: int, pct: bool = False) -> str:
    k = 100 if pct else 1
    return f"{_n(k * t[0], d)} [{_n(k * t[1], d)}, {_n(k * t[2], d)}]"


def table(
    records: Sequence[Mapping[str, Any]],
    *,
    gates: Mapping[tuple[str, str, float], str] | None = None,
) -> str:
    """The headline table, its caption first. `gates` is the gate's cell per row
    (ballast/gate.py); a row it has not decided is blank."""
    if not records:
        raise ValueError("no measured replay to report")
    ps = sorted({float(r["p"]) for r in records})
    machines = sorted({t for r in records for t in r["instance_types"]})
    regions = sorted({str(r["region"]) for r in records})
    dates = sorted(str(r["started_at_utc"])[:10] for r in records)
    priced = sorted({str(r["prices_read_on"]) for r in records})
    lines = [
        f"**What a correct answer costs under real traffic.** 06's 2B extractor on "
        f"{', '.join(machines)} in {', '.join(regions)}, {dates[0]} to {dates[-1]}; the Azure "
        f"trace's arrivals thinned to p {', '.join(f'{p:g}' for p in ps)} and replayed in real "
        f"time, each request one of 06's graded filings. Cost is what the machines up during the "
        f"hour billed at the dated prices ({', '.join(priced)}): for A one on-demand machine, "
        f"for B to D the GPU machines, two system nodes and the EKS control plane. Correct is "
        f"every field right by 06's grader; a failed or timed-out request is wrong and never "
        f"finishes. Latency is send to last token. Point and 95% block-bootstrap interval over "
        f"five-minute windows; target p95 within {TARGET_S} s. "
        f"Gate vs unloaded is the 03 release gate against the concurrency-1 run, one request "
        f"drawn per filing: a row passes when each of the fifteen fields is non-inferior by three "
        f"points and the mean field accuracy (its change shown, in points, over every request) by "
        f"one; a failed request is wrong in every field. Generated by `ballast report` "
        f"from results/replays/.",
        "",
        "| Configuration | Trace window | p | Runs | Requests | Failed | Cost of the hour (US$) "
        "| Cost per 1,000 correct (US$) | Correct | p50 (s) | p95 (s) | p99 (s) | Inside target "
        "| Gate vs unloaded |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    cells: dict[tuple[str, str, float], list[Mapping[str, Any]]] = {}
    for r in records:
        cells.setdefault((r["configuration"], r["window"], float(r["p"])), []).append(r)
    order = sorted(
        cells,
        key=lambda k: (WINDOWS.index(k[1]), -k[2], list(CONFIGURATIONS).index(k[0])),
    )
    for key in order:
        mine = cells[key]
        per, share, p50, p95, p99, inside = cell_stats(mine)
        hour = [float(r["cost"]["usd"]) for r in mine]
        lines.append(
            f"| {CONFIGURATIONS[key[0]]} | {key[1]} | {key[2]:g} | {len(mine)} | "
            f"{sum(r['requests'] for r in mine):,} | {sum(r['failed'] for r in mine):,} | "
            f"{', '.join(f'{h:.2f}' for h in hour)} | {_ci(per, 2)} | {_ci(share, 1, True)}% | "
            f"{_ci(p50, 1)} | {_ci(p95, 1)} | {_ci(p99, 1)} | {_ci(inside, 0, True)}% | "
            f"{(gates or {}).get(key, '')} |"
        )
    return "\n".join(lines)
