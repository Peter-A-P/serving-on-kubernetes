"""What a reclaim cost one run, from its records (PLAN.md 2.9, docs/reclaim.md).

Inputs, all kept in the run's bundle:

- the replay's request records and its start (`ballast/replay`): offsets on the replay's
  clock, which started at `started_unix`;
- the notice (`ballast reclaim kill`): when FIS sent it, to which instance;
- the capacity samples (`ballast reclaim watch`): every few seconds, the ready replicas of the
  scaled deployment and of the spare, and the serve-gpu nodes;
- each GPU instance's end, as EC2 recorded it (`Server.SpotInstanceTermination` for a spot
  reclaim, planned or not).

From them:

- **seconds to full capacity**: from the notice until as many replicas are ready to serve as
  were just before it. Zero if the count never fell; None if it was not back by the end.
- **failed requests**: requests sent in the comparison span after the notice that did not
  succeed. A failure is a timeout or an error; retries are off, so none were retried.
- **latency**: p95 of send to last token over the same span, a failure counted as never
  finishing, against the same span before the notice.
- **unplanned reclaims**: GPU instances that ended in a spot termination and were not the
  target. Kept and reported, never filtered out (CLAUDE.md).
"""

from __future__ import annotations

import datetime as dt
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

SPOT_TERMINATION = "Server.SpotInstanceTermination"


@dataclass(frozen=True)
class Recovery:
    reclaimed: bool
    notice_s: float | None
    capacity_before: int | None
    seconds_to_full: float | None
    lowest_capacity: int | None
    sent_before: int
    failed_before: int
    sent_after: int
    failed_after: int
    failed_total: int
    p95_before_s: float
    p95_after_s: float
    unplanned: tuple[str, ...]


def _ready(sample: Mapping[str, Any]) -> int:
    return int(sample.get("scaled_ready", 0)) + int(sample.get("spare_ready", 0))


def _p95(latencies: Sequence[float]) -> float:
    if not latencies:
        return math.nan
    return float(np.quantile(np.asarray(latencies, dtype=np.float64), 0.95, method="higher"))


def _latency(r: Mapping[str, Any]) -> float:
    return float(r["done_s"]) - float(r["sent_s"]) if r.get("ok") else math.inf


def capacity(
    samples: Sequence[Mapping[str, Any]], notice_unix: float
) -> tuple[int, float | None, int]:
    """Ready replicas just before the notice; seconds until that many were ready again after a
    fall (0 if it never fell, None if not again by the last sample); the lowest count after."""
    # A sample that failed to read is a gap, never a count of zero.
    ordered = sorted((s for s in samples if "error" not in s), key=lambda s: float(s["t"]))
    before = [s for s in ordered if float(s["t"]) <= notice_unix]
    after = [s for s in ordered if float(s["t"]) > notice_unix]
    if not before or not after:
        raise ValueError("the capacity samples must cover the notice on both sides")
    full = _ready(before[-1])
    lowest = min(_ready(s) for s in after)
    fell = next((i for i, s in enumerate(after) if _ready(s) < full), None)
    if fell is None:
        return full, 0.0, lowest
    back = next((s for s in after[fell:] if _ready(s) >= full), None)
    return full, (float(back["t"]) - notice_unix) if back else None, lowest


def recovery(
    records: Sequence[Mapping[str, Any]],
    *,
    started_unix: float,
    kill: Mapping[str, Any],
    samples: Sequence[Mapping[str, Any]],
    instances: Mapping[str, str],
    span_s: float,
) -> Recovery:
    target = str(kill.get("instance_id", ""))
    unplanned = tuple(
        sorted(i for i, why in instances.items() if why == SPOT_TERMINATION and i != target)
    )
    failed_total = sum(1 for r in records if not r.get("ok"))
    if "notice_unix" not in kill:
        return Recovery(
            reclaimed=False,
            notice_s=None,
            capacity_before=None,
            seconds_to_full=None,
            lowest_capacity=None,
            sent_before=0,
            failed_before=0,
            sent_after=0,
            failed_after=0,
            failed_total=failed_total,
            p95_before_s=math.nan,
            p95_after_s=math.nan,
            unplanned=unplanned,
        )
    notice_unix = float(kill["notice_unix"])
    notice_s = notice_unix - started_unix
    full, to_full, lowest = capacity(samples, notice_unix)
    before = [r for r in records if notice_s - span_s <= float(r["sent_s"]) < notice_s]
    after = [r for r in records if notice_s <= float(r["sent_s"]) < notice_s + span_s]
    return Recovery(
        reclaimed=True,
        notice_s=notice_s,
        capacity_before=full,
        seconds_to_full=to_full,
        lowest_capacity=lowest,
        sent_before=len(before),
        failed_before=sum(1 for r in before if not r.get("ok")),
        sent_after=len(after),
        failed_after=sum(1 for r in after if not r.get("ok")),
        failed_total=failed_total,
        p95_before_s=_p95([_latency(r) for r in before]),
        p95_after_s=_p95([_latency(r) for r in after]),
        unplanned=unplanned,
    )


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def load(run: Path, *, span_s: float) -> Recovery:
    """The recovery of the run whose bundle is in `run` (`.github/workflows/reclaim.yml`)."""
    result = json.loads((run / "replay" / "result.json").read_text(encoding="utf-8"))
    instances = run / "instances.json"
    return recovery(
        _jsonl(run / "replay" / "records.jsonl"),
        started_unix=dt.datetime.fromisoformat(result["started_at_utc"]).timestamp(),
        kill=json.loads((run / "kill.json").read_text(encoding="utf-8")),
        samples=_jsonl(run / "capacity.jsonl"),
        instances=json.loads(instances.read_text(encoding="utf-8")) if instances.exists() else {},
        span_s=span_s,
    )


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """A 95% interval for a share k/n."""
    if n == 0:
        return math.nan, math.nan
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)
