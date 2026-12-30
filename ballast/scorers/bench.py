"""The scorer table (PLAN.md 2.10): p50, p99 and US$ per million scores, by batch size.

Three ways of running the same trees:

- `onnxruntime`: in the caller's own process on one CPU thread, which is how 09 runs its
  scorer: one row is too small to split across threads.
- `triton-cpu`: Triton's FIL backend on the GPU machine's CPU, called over localhost. It is
  here to separate what the server costs from what the card gives, and is not priced.
- `triton-gpu`: the same server and call, with the trees on the L4.

One caller, one call at a time, each cell for a fixed time after a warm-up, cut into equal
blocks. Intervals are a bootstrap over the blocks. US$ per million scores is the machine's
hourly price over what that one caller got through, machine busy, so a batch of one is what
09's stream pays and the largest batch is the most the card can be made to look like.

Triton is called with its binary HTTP body, not JSON: at large batches the time would
otherwise be spent printing numbers.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from ballast import cost
from ballast.scorers import models
from ballast.scorers.models import Rows

ARMS = {
    "onnxruntime": "ONNX Runtime, in process, CPU",
    "triton-cpu": "Triton FIL, CPU",
    "triton-gpu": "Triton FIL, L4",
}
#: 09's tolerance between a booster and its export (its ADR 19).
TOLERANCE = 1e-4
BATCHES = (1, 64, 1024, 16384, 131072)
#: Past this a CPU's rate no longer moves (flat from 1,024 rows on the laptop, 2026-12-29) and
#: one call takes seconds; only the card is asked for more.
CPU_MAX_BATCH = 16384
#: A block's p99 needs a hundred calls to be anything but its slowest one.
P99_CALLS = 100
BLOCKS = 20
POOL = 1 << 18

Score = Callable[[Rows], Rows]


class ScoresDiffer(ValueError):
    """A served model does not give the scores of the export it was made from."""


def onnx_scorer(data: bytes) -> Score:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name

    def score(x: Rows) -> Rows:
        out: Rows = session.run(["probabilities"], {name: x})[0][:, 1]
        return out

    return score


def triton_body(x: Rows) -> tuple[bytes, dict[str, str]]:
    head = json.dumps(
        {
            "inputs": [
                {
                    "name": "input__0",
                    "shape": list(x.shape),
                    "datatype": "FP32",
                    "parameters": {"binary_data_size": x.nbytes},
                }
            ],
            "parameters": {"binary_data_output": True},
        }
    ).encode()
    return head + x.tobytes(), {
        "content-type": "application/octet-stream",
        "inference-header-content-length": str(len(head)),
    }


def triton_scores(response: httpx.Response) -> Rows:
    response.raise_for_status()
    n = int(response.headers["inference-header-content-length"])
    out = json.loads(response.content[:n])["outputs"][0]
    if out["datatype"] != "FP32":
        raise ValueError(f"expected FP32 scores, got {out['datatype']}")
    return np.frombuffer(response.content[n:], dtype=np.float32).reshape(-1)


def triton_scorer(client: httpx.Client, base_url: str, model: str) -> Score:
    url = f"{base_url.rstrip('/')}/v2/models/{model}/infer"

    def score(x: Rows) -> Rows:
        body, headers = triton_body(x)
        return triton_scores(client.post(url, content=body, headers=headers))

    return score


def check_parity(want: Rows, got: Rows, name: str) -> float:
    if want.shape != got.shape:
        raise ScoresDiffer(f"{name}: {got.shape} scores for {want.shape} rows")
    worst = float(np.abs(want - got).max())
    if not worst <= TOLERANCE:  # a NaN fails too
        raise ScoresDiffer(f"{name}: a score differs by {worst:.2g}, more than {TOLERANCE}")
    return worst


def time_cell(
    score: Score,
    pool: Rows,
    batch: int,
    *,
    seconds: float,
    clock: Callable[[], int] = time.perf_counter_ns,
) -> list[dict[str, float]]:
    """Calls of `batch` rows for `seconds`, in `BLOCKS` equal blocks: each block's calls, p50,
    p99 (ms) and scores a second. A tenth of the time again goes first, untimed, to warm up."""
    at = 0

    def rows() -> Rows:
        nonlocal at
        if at + batch > len(pool):
            at = 0
        x = pool[at : at + batch]
        at += batch
        return x

    end = clock() + int(seconds * 1e8)
    while clock() < end:
        score(rows())
    out = []
    for _ in range(BLOCKS):
        ms = []
        begin = clock()
        end = begin + int(seconds / BLOCKS * 1e9)
        last = begin
        while last < end:
            x = rows()
            start = clock()
            score(x)
            last = clock()
            ms.append((last - start) / 1e6)
        out.append(
            {
                "calls": len(ms),
                "p50_ms": round(float(np.quantile(ms, 0.5)), 5),
                "p99_ms": round(float(np.quantile(ms, 0.99)), 5),
                "per_s": round(len(ms) * batch / ((last - begin) / 1e9), 2),
            }
        )
    return out


def run(
    arms: Sequence[str],
    *,
    run_id: str,
    instance_type: str,
    environment: str,
    cache: Path,
    triton_url: str,
    batches: Sequence[int] = BATCHES,
    seconds: float = 10.0,
) -> dict[str, Any]:
    cells = []
    with httpx.Client(timeout=60) as client:
        for s in models.SCORERS.values():
            data = models.load(s, cache)
            pool = models.inputs(models.parse(data), max(*batches, POOL if seconds >= 5 else 4096))
            reference = onnx_scorer(data)
            check = pool[:4096]
            want = reference(check)
            for arm in arms:
                if arm == "onnxruntime":
                    score = reference
                else:
                    device = arm.removeprefix("triton-")
                    score = triton_scorer(client, triton_url, models.triton_name(s.name, device))
                worst = check_parity(want, score(check), f"{s.name} on {arm}")
                for batch in batches:
                    if batch > CPU_MAX_BATCH and arm != "triton-gpu":
                        continue
                    cells.append(
                        {
                            "scorer": s.name,
                            "arm": arm,
                            "batch": batch,
                            "max_difference": worst,
                            "blocks": time_cell(score, pool, batch, seconds=seconds),
                        }
                    )
    return {
        "run_id": run_id,
        "kind": "scorers",
        "environment": environment,
        "started_at_utc": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "instance_type": instance_type,
        "seconds_per_cell": seconds,
        "cells": cells,
    }


# --- The table -------------------------------------------------------------------------------


def _interval(values: Sequence[float], *, reps: int = 2000, seed: int = 0) -> tuple[float, ...]:
    """Mean over the blocks and its 95% bootstrap interval."""
    x = np.asarray(values, dtype=np.float64)
    rng = np.random.default_rng(seed)
    boots = x[rng.integers(0, len(x), (reps, len(x)))].mean(axis=1)
    lo, hi = np.quantile(boots, [0.025, 0.975])
    return float(x.mean()), float(lo), float(hi)


def _sig(x: float) -> str:
    """Three significant figures, never in exponent form."""
    if x == 0:
        return "0"
    digits = max(0, 2 - int(np.floor(np.log10(abs(x)))))
    return f"{x:,.{digits}f}"


def _cell(t: tuple[float, ...]) -> str:
    return f"{_sig(t[0])} [{_sig(t[1])}, {_sig(t[2])}]"


def usd_per_million(per_s: float, usd_per_hour: float) -> float:
    return usd_per_hour / 3600 / per_s * 1e6


def price(record: Mapping[str, Any], prices: cost.Prices) -> dict[str, Any]:
    """A measured run with its machine's on-demand price, as it is committed."""
    if record["environment"] != "measured":
        raise ValueError(f"{record['run_id']} is a {record['environment']} run, not a measured one")
    return {
        **record,
        "usd_per_hour": prices.on_demand[record["instance_type"]],
        "prices_read_on": prices.read_on.isoformat(),
        "region": prices.region,
    }


def table(runs: Sequence[Mapping[str, Any]]) -> str:
    for r in runs:
        if r["environment"] != "measured":
            raise ValueError(f"{r['run_id']} is a {r['environment']} run; only measured runs count")
    cells: dict[tuple[str, str, int], tuple[Mapping[str, Any], str]] = {}
    for r in runs:
        for c in r["cells"]:
            key = (c["scorer"], c["arm"], int(c["batch"]))
            if key in cells:
                raise ValueError(f"{key} was measured twice; the table takes one run of each")
            cells[key] = (c, str(r["instance_type"]))
    dates = sorted({str(r["started_at_utc"])[:10] for r in runs})
    when = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"
    on_demand = {str(r["instance_type"]): float(r["usd_per_hour"]) for r in runs}
    machines = sorted(on_demand)
    read_on = ", ".join(sorted({str(r["prices_read_on"]) for r in runs}))
    region = ", ".join(sorted({str(r["region"]) for r in runs}))
    prices = ", ".join(f"{m} US${on_demand[m]:.4f} an hour" for m in machines)
    lines = [
        f"**The tree scorers, CPU against GPU.** 09's and 17's XGBoost scorers, the same trees in "
        f"every row, in {region}, {when}; on-demand prices of {read_on}: "
        f"{prices}. One caller, one call at a time; rows drawn by seed from each model's own "
        f"split thresholds, not transactions. Mean over {BLOCKS} blocks of a block's p50, p99 "
        f"and rate, with a 95% bootstrap interval over blocks. US$ per million is the whole "
        f"machine's price over that one caller's rate, machine busy; Triton on the GPU machine's "
        f"CPU is there to show the server's own cost and is not priced. Generated by `ballast "
        f"report` from results/scorers/.",
        "",
        "| Scorer | Served by | Machine | Rows a call | p50 (ms) | p99 (ms) | Scores a second | "
        "US$ per million scores |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in models.SCORERS.values():
        for arm, label in ARMS.items():
            for batch in sorted({b for n, a, b in cells if (n, a) == (s.name, arm)}):
                c, machine = cells[(s.name, arm, batch)]
                blocks = c["blocks"]
                rate = _interval([b["per_s"] for b in blocks])
                usd = "not priced"
                if arm != "triton-cpu":
                    # A higher rate is a lower cost: the interval's ends swap.
                    hourly = on_demand[machine]
                    usd = _cell(
                        (
                            usd_per_million(rate[0], hourly),
                            usd_per_million(rate[2], hourly),
                            usd_per_million(rate[1], hourly),
                        )
                    )
                p99 = "too few calls"
                if min(b["calls"] for b in blocks) >= P99_CALLS:
                    p99 = _cell(_interval([b["p99_ms"] for b in blocks]))
                lines.append(
                    f"| {s.label} | {label} | {machine} | {batch:,} | "
                    f"{_cell(_interval([b['p50_ms'] for b in blocks]))} | "
                    f"{p99} | {_cell(rate)} | {usd} |"
                )
    return "\n".join(lines)
