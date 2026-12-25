"""The 03 gate's files and its column: failures are wrong, and a stale decision is not shown."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from ballast import answers, gate, headline, report
from ballast.requests.grade import FIELD_NAMES

ALL = (1 << len(FIELD_NAMES)) - 1
FILINGS = [f"f{i}" for i in range(200)]


def closed(**over: Any) -> dict[str, Any]:
    rows = [[f, 1, ALL, "same"] for f in FILINGS]
    return {"run_id": "ref", "kernels": "default", "concurrency": 1, "rows": rows, **over}


def replay(*, fail_every: int = 0, repeats: int = 4, run_id: str = "r1") -> dict[str, Any]:
    out: list[list[Any]] = []
    for i in range(repeats * len(FILINGS)):
        failed = bool(fail_every) and i % fail_every == 0
        filing = FILINGS[i % len(FILINGS)]
        out.append(
            [float(i), None, 0, 0, filing, None]
            if failed
            else [float(i), 5.0, 1, ALL, filing, "same"]
        )
    return {
        "run_id": run_id,
        "configuration": "D",
        "window": "busiest",
        "p": 0.03,
        "outcomes": out,
    }


KEY = ("D", "busiest", 0.03)


def decision(verdict: str, base: bytes, cand: bytes, *, delta: float = 0.03) -> dict[str, Any]:
    return {
        "baseline": {"file_sha256": hashlib.sha256(base).hexdigest()},
        "candidate": {"file_sha256": hashlib.sha256(cand).hexdigest()},
        "suites": [{"suite": f, "delta": delta, "verdict": verdict} for f in FIELD_NAMES],
    }


def test_the_draw_keeps_failures_a_majority_would_hide() -> None:
    # Every filing is asked nine times and one request in seven fails: by majority none is wrong.
    drawn = gate.draw([replay(fail_every=7, repeats=9)])
    assert set(drawn) == set(FILINGS)
    wrong = sum(1 for o in drawn.values() if o[3] == 0)
    assert 10 <= wrong <= 50  # 200/7 is 29


def test_the_draw_is_the_same_whatever_order_the_runs_are_read_in() -> None:
    a, b = replay(run_id="r1"), replay(run_id="r2", fail_every=3)
    assert gate.draw([a, b]) == gate.draw([b, a])


def test_a_failed_request_is_wrong_and_not_ungradeable() -> None:
    _, rows = gate.sides([closed()], [replay(fail_every=1)])
    for suite in json.loads(rows[KEY])["suites"].values():
        assert suite["ungradeable_items"] == 0
        assert set(suite["outcomes"].values()) == {False} and len(suite["outcomes"]) == 200


def test_a_decision_on_other_files_or_margins_is_not_shown() -> None:
    base, rows = gate.sides([closed()], [replay()])
    good = decision("pass", base, rows[KEY])
    assert gate.cells([closed()], [replay()], [good])[KEY].startswith("pass: 15 of 15")
    # A second run of the row changes its file: the old decision no longer covers it.
    assert gate.cells([closed()], [replay(), replay(run_id="r2", fail_every=3)], [good]) == {}
    loose = decision("pass", base, rows[KEY], delta=0.05)
    assert gate.cells([closed()], [replay()], [loose]) == {}


def test_the_one_point_margin_rejects_what_the_field_margin_passes() -> None:
    runs = [replay(fail_every=50)]  # two points of mean accuracy lost to failures
    base, rows = gate.sides([closed()], runs)
    cell = gate.cells([closed()], runs, [decision("pass", base, rows[KEY])])[KEY]
    assert cell.startswith("rejected: 15 of 15 fields, mean -2.0")


def test_a_block_rejects_and_a_warning_is_not_a_pass() -> None:
    base, rows = gate.sides([closed()], [replay()])
    for verdict, word in (("block", "rejected"), ("warn", "not decided")):
        cell = gate.cells([closed()], [replay()], [decision(verdict, base, rows[KEY])])[KEY]
        assert cell.startswith(f"{word}: 0 of 15")


def test_one_reference_and_only_one() -> None:
    with pytest.raises(ValueError, match="one default concurrency-1"):
        gate.reference_run([closed(), closed(run_id="again")])


def test_every_committed_row_is_decided_on_the_files_the_records_make() -> None:
    results = Path(__file__).resolve().parents[1] / "results"
    replays = headline.read_all(results / "replays")
    ledger = gate.read_ledger(results / "gate" / "ledger.jsonl")
    cells = gate.cells(answers.read_all(results / "closed"), replays, ledger)
    assert set(cells) == set(gate.rows_by_key(replays)), "run tools/gate.sh again"
    readme = (results.parent / "README.md").read_text(encoding="utf-8")
    assert report.fill(readme, "headline", headline.table(replays, gates=cells)) == readme
