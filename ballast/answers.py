"""Same answers, literally (PLAN.md 2.5): the closed-loop runs, and the replay's answers, held
against the unloaded reference.

`extract` reduces one closed run (`ballast closed`: every test filing once at a fixed
concurrency, default or batch-invariant kernels) to `results/closed/<run>.json`: per filing,
whether every field was right, the field mask and the answer's hash. `table` renders the
same-answers table:

- **Answers identical**: the share of filings whose answer is byte for byte the one the
  concurrency-1 run with the same kernels gave (the invariant mode's claim is exactly this),
  with a Wilson interval over filings. A failed request is not identical.
- **Field accuracy delta**: the paired difference in the share of fields right, in points,
  against the same reference, with a bootstrap interval over filings.
- **Requests a second**: 705 answers over the run's span, one run, so no interval.
- **Under the replay**: each measured replay's answers, request by request, against the
  default concurrency-1 run, which is the gate's unloaded reference too (PLAN.md 2.4).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from smallprint.data.build import SplitItem

from ballast.reclaim.recovery import wilson
from ballast.replay.client import RequestRecord
from ballast.requests import grade

CONCURRENCIES = (1, 8, 32, 64)
KERNELS = {"default": "vLLM default", "invariant": "vLLM batch-invariant"}
N_FIELDS = len(grade.FIELD_NAMES)


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def extract(run: Path, items: Sequence[SplitItem]) -> dict[str, Any]:
    header = _json(run / "run.json")
    if header.get("kind") != "closed":
        raise ValueError(f"{run.name} is not a closed run")
    if header["environment"] != "measured":
        raise ValueError(f"{run.name} is a {header['environment']} run; only measured runs count")
    result = _json(run / "result.json")
    records = [
        RequestRecord.model_validate_json(line)
        for line in (run / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    if len(records) != len(items) or len({r.filing_id for r in records}) != len(items):
        raise ValueError(f"{run.name}: a closed run answers every filing once")
    outcomes = grade.grade(records, items)
    return {
        "run_id": header["run_id"],
        "concurrency": header["concurrency"],
        "kernels": header["kernels"],
        "started_at_utc": result["started_at_utc"],
        "requests": len(outcomes),
        "failed": sum(1 for o in outcomes if not o.ok),
        "span_s": round(max(r.done_s for r in records), 3),
        "rows": [[o.filing_id, int(o.correct), o.fields, o.answer_sha] for o in outcomes],
    }


def _share(mask: int) -> float:
    return mask.bit_count() / N_FIELDS


def _paired(diffs: Sequence[float], *, reps: int = 2000, seed: int = 0) -> tuple[float, ...]:
    x = np.asarray(diffs, dtype=np.float64)
    rng = np.random.default_rng(seed)
    boots = x[rng.integers(0, len(x), (reps, len(x)))].mean(axis=1)
    lo, hi = np.quantile(boots, [0.025, 0.975])
    return float(x.mean()), float(lo), float(hi)


def compare(
    answers: Sequence[tuple[str, int, str | None]], reference: Mapping[str, tuple[int, str | None]]
) -> tuple[int, int, tuple[float, ...]]:
    """Against the reference (filing -> fields, hash): answers identical, answers compared,
    and the field accuracy delta in points with its interval, paired by filing (a filing
    answered more than once, as in a replay, is the mean of its answers)."""
    same = 0
    per: dict[str, list[float]] = {}
    for filing, fields, sha in answers:
        ref_fields, ref_sha = reference[filing]
        same += int(sha is not None and sha == ref_sha)
        per.setdefault(filing, []).append(100 * (_share(fields) - _share(ref_fields)))
    return same, len(answers), _paired([sum(v) / len(v) for v in per.values()])


def _cell_share(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.1f}% [{100 * lo:.1f}, {100 * hi:.1f}]"


def _cell_delta(d: tuple[float, ...]) -> str:
    return f"{d[0]:+.2f} [{d[1]:+.2f}, {d[2]:+.2f}]"


def table(closed: Sequence[Mapping[str, Any]], replays: Sequence[Mapping[str, Any]]) -> str:
    runs = {(r["kernels"], int(r["concurrency"])): r for r in closed}
    if ("default", 1) not in runs:
        raise ValueError("no default concurrency-1 run: nothing to compare against")
    dates = sorted(str(r["started_at_utc"])[:10] for r in closed)
    lines = [
        f"**Same answers under load.** 06's 2B on one g6.xlarge (L4) in us-east-1, {dates[0]} to "
        f"{dates[-1]}, temperature 0, all 705 test filings at each concurrency, closed loop. "
        f"Identical is byte for byte against the concurrency-1 run with the same kernels (Wilson "
        f"interval over filings); the delta is the paired change in the share of fields right, in "
        f"points (bootstrap over filings). Under the replay: every request of the measured "
        f"replays against the default concurrency-1 run. A failed request is never identical. "
        f"Generated by `ballast report` from results/closed/ and results/replays/.",
        "",
        "| Mode | Concurrency | Answers identical | Field accuracy delta (points) | All fields "
        "right | Failed | Requests a second |",
        "|---|---|---|---|---|---|---|",
    ]
    for kernels, label in KERNELS.items():
        ref = runs.get((kernels, 1))
        for c in CONCURRENCIES:
            r = runs.get((kernels, c))
            if r is None:
                continue
            right = sum(row[1] for row in r["rows"])
            rate = r["requests"] / r["span_s"] if r["span_s"] else math.nan
            if c == 1 or ref is None:
                ident, delta = "reference", ""
            else:
                reference = {f: (fields, sha) for f, _, fields, sha in ref["rows"]}
                same, n, d = compare([(f, fl, s) for f, _, fl, s in r["rows"]], reference)
                ident, delta = _cell_share(same, n), _cell_delta(d)
            lines.append(
                f"| {label} | {c} | {ident} | {delta} | {_cell_share(right, r['requests'])} | "
                f"{r['failed']} | {rate:.2f} |"
            )
    if ("invariant", 1) in runs:
        inv = runs[("invariant", 1)]
        reference = {f: (fl, s) for f, _, fl, s in runs[("default", 1)]["rows"]}
        same, n, d = compare([(f, fl, s) for f, _, fl, s in inv["rows"]], reference)
        lines.append(
            f"| Batch-invariant against default, both alone | 1 | {_cell_share(same, n)} | "
            f"{_cell_delta(d)} | | | |"
        )
    reference = {f: (fl, s) for f, _, fl, s in runs[("default", 1)]["rows"]}
    for conf in sorted({str(r["configuration"]) for r in replays}):
        mine = [r for r in replays if r["configuration"] == conf]
        rows = [(o[4], o[3], o[5]) for r in mine for o in r["outcomes"]]
        same, n, d = compare(rows, reference)
        failed = sum(int(r["failed"]) for r in mine)
        lines.append(
            f"| Under the replay, configuration {conf} ({len(mine)} runs) | trace | "
            f"{_cell_share(same, n)} | {_cell_delta(d)} | | {failed} | |"
        )
    return "\n".join(lines)


def write(record: Mapping[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{record['run_id']}.json"
    path.write_text(json.dumps(record, separators=(",", ":")) + "\n", encoding="utf-8")
    return path


def read_all(out_dir: Path) -> list[dict[str, Any]]:
    return [_json(p) for p in sorted(out_dir.glob("*.json"))]
