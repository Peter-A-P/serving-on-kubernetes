"""The 03 gate on each configuration against the unloaded reference (PLAN.md 2.4).

The gate (AI Release Gate, project 03) decides; this module hands it files and reads back what
it decided. `export` writes, per headline row, what 03's `outcomes_file` adapter reads: 06's
own spec (one suite per field, three points a field, imported from its package), the reference
side (the default concurrency-1 closed run) and the row's side.

**One request per filing, drawn by seed.** The gate pairs one outcome per item and treats items
as independent, and a replay asks about the same filing many times. Every request as an item
would count correlated answers as independent; a majority over a filing's requests would hide
failures (a filing asked thirteen times and failed twice is still "right"). One request drawn
at random per filing keeps both: independent items, and a failure as likely to be drawn as it
was to happen. A failed request is wrong in every field, not ungradeable (CLAUDE.md).

**Two margins, both 06's, and a row must clear both.** The gate's three points a field, and
06's rule for shipping a format: the lower bound of the paired change in mean field accuracy
above minus one point (`answers.compare`, which reads every request).

The side files are rebuilt byte for byte from the committed records, so they are not committed:
the gate's ledger (`results/gate/ledger.jsonl`) names each by its hash, and `cells` shows a
decision only when the hash is that of the files the records make now. A run added since makes
the row blank until the gate is run again.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from smallprint.gate import spec as smallprint_spec
from smallprint.gate import suite_key

from ballast import answers
from ballast.requests.grade import FIELD_NAMES

SPEC_NAME = "serving-on-kubernetes"
#: 06's margin on mean field accuracy, points (its docs/serving.md).
MEAN_MARGIN = 1.0
DRAW_SEED = 0
REFERENCE = "reference"

#: Configuration, window and p: a headline row.
Key = tuple[str, str, float]


def spec() -> dict[str, Any]:
    """06's gate spec under this project's name."""
    return {**smallprint_spec(), "name": SPEC_NAME}


def rows_by_key(replays: Sequence[Mapping[str, Any]]) -> dict[Key, list[Mapping[str, Any]]]:
    out: dict[Key, list[Mapping[str, Any]]] = {}
    for r in replays:
        out.setdefault((r["configuration"], r["window"], float(r["p"])), []).append(r)
    return out


def name(key: Key) -> str:
    return f"{key[0].lower()}-{key[1]}-p{key[2]:g}"


def draw(runs: Sequence[Mapping[str, Any]], *, seed: int = DRAW_SEED) -> dict[str, list[Any]]:
    """One request per filing, each of a filing's requests over the runs equally likely."""
    asked: dict[str, list[list[Any]]] = {}
    for r in sorted(runs, key=lambda r: str(r["run_id"])):
        for o in r["outcomes"]:
            asked.setdefault(o[4], []).append(o)
    rng = np.random.default_rng(seed)
    return {f: asked[f][int(rng.integers(len(asked[f])))] for f in sorted(asked)}


def _side(label: str, masks: Mapping[str, int], p50_ms: float, source: dict[str, str]) -> bytes:
    suites = {
        suite_key(field): {
            "suite": suite_key(field),
            "outcomes": {f: bool(m >> i & 1) for f, m in sorted(masks.items())},
            "ungradeable_items": 0,
            "calls": len(masks),
            "latency_p50_ms": p50_ms,
            # Cost is the headline's, per hour of machines; the spec asks the gate for none.
            "cost_usd": 0.0,
            "uncosted_calls": len(masks),
        }
        for i, field in enumerate(FIELD_NAMES)
    }
    body = {"label": label, "source": source, "suites": suites}
    return (json.dumps(body, separators=(",", ":")) + "\n").encode()


def reference_run(closed: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    found = [r for r in closed if r["kernels"] == "default" and int(r["concurrency"]) == 1]
    if len(found) != 1:
        raise ValueError(f"the gate wants one default concurrency-1 run, not {len(found)}")
    return found[0]


def sides(
    closed: Sequence[Mapping[str, Any]], replays: Sequence[Mapping[str, Any]]
) -> tuple[bytes, dict[Key, bytes]]:
    """The reference's side file and every row's, as the bytes the gate hashes."""
    ref = reference_run(closed)
    base = _side(
        "unloaded, one request at a time",
        {f: fields for f, _, fields, _ in ref["rows"]},
        0.0,  # a closed record keeps no latencies, and the spec asks the gate for none
        {"run_id": str(ref["run_id"])},
    )
    out = {}
    for key, runs in rows_by_key(replays).items():
        drawn = draw(runs)
        answered = [o[1] for o in drawn.values() if o[1] is not None]
        out[key] = _side(
            name(key),
            {f: o[3] for f, o in drawn.items()},
            round(1000 * float(np.median(answered)), 1) if answered else 0.0,
            {
                "run_id": ",".join(sorted(str(r["run_id"]) for r in runs)),
                "draw_seed": str(DRAW_SEED),
            },
        )
    return base, out


def export(
    out_dir: Path, closed: Sequence[Mapping[str, Any]], replays: Sequence[Mapping[str, Any]]
) -> list[Path]:
    """Write spec.yaml, reference.json and one side file per row; the rows' paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "spec.yaml").write_text(
        yaml.safe_dump(spec(), sort_keys=False), encoding="utf-8", newline="\n"
    )
    base, rows = sides(closed, replays)
    (out_dir / f"{REFERENCE}.json").write_bytes(base)
    paths = []
    for key, body in rows.items():
        paths.append(out_dir / f"{name(key)}.json")
        paths[-1].write_bytes(body)
    return paths


def read_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def _decision(
    ledger: Sequence[Mapping[str, Any]], base_sha: str, cand_sha: str
) -> Mapping[str, Any] | None:
    """The latest decision on exactly these two files, under the spec's suites and margins."""
    margins = {s["key"]: spec()["delta_points"] / 100 for s in spec()["suites"]}
    for rec in reversed(ledger):
        if (rec["baseline"]["file_sha256"], rec["candidate"]["file_sha256"]) != (
            base_sha,
            cand_sha,
        ):
            continue
        if {s["suite"]: round(float(s["delta"]), 9) for s in rec["suites"]} == margins:
            return rec
    return None


def cells(
    closed: Sequence[Mapping[str, Any]],
    replays: Sequence[Mapping[str, Any]],
    ledger: Sequence[Mapping[str, Any]],
) -> dict[Key, str]:
    """The headline's gate column: a row the gate has not decided as it stands is left out."""
    base, rows = sides(closed, replays)
    ref = {f: (fields, sha) for f, _, fields, sha in reference_run(closed)["rows"]}
    by_key = rows_by_key(replays)
    out = {}
    for key, body in rows.items():
        rec = _decision(ledger, hashlib.sha256(base).hexdigest(), hashlib.sha256(body).hexdigest())
        if rec is None:
            continue
        verdicts = [str(s["verdict"]) for s in rec["suites"]]
        passed = verdicts.count("pass")
        _, _, mean = answers.compare(
            [(o[4], o[3], o[5]) for r in by_key[key] for o in r["outcomes"]], ref
        )
        mean_ok = mean[1] > -MEAN_MARGIN
        if "block" in verdicts or not mean_ok:
            word = "rejected"
        else:
            word = "pass" if passed == len(verdicts) else "not decided"
        out[key] = (
            f"{word}: {passed} of {len(verdicts)} fields, mean {mean[0]:+.1f} "
            f"[{mean[1]:+.1f}, {mean[2]:+.1f}]"
        )
    return out
