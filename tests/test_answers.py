"""Same answers: identity and the paired delta against the reference, and the table."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ballast import answers
from ballast.requests import grade

FULL = (1 << len(grade.FIELD_NAMES)) - 1


def closed(kernels: str, c: int, rows: list[list[object]]) -> dict[str, object]:
    return {
        "run_id": f"{kernels}-{c}",
        "concurrency": c,
        "kernels": kernels,
        "started_at_utc": "2026-12-20T00:00:00+00:00",
        "requests": len(rows),
        "failed": sum(1 for r in rows if r[3] is None),
        "span_s": 100.0,
        "rows": rows,
    }


REF = [[f"f{i}", 1, FULL, f"h{i}"] for i in range(10)]


def test_identity_and_delta_against_the_reference() -> None:
    reference: dict[str, tuple[int, str | None]] = {f"f{i}": (FULL, f"h{i}") for i in range(10)}
    # two answers differ: one still right, one loses a field; one request failed
    rows: list[tuple[str, int, str | None]] = [(f"f{i}", FULL, f"h{i}") for i in range(7)]
    rows += [("f7", FULL, "other"), ("f8", FULL >> 1, "other"), ("f9", 0, None)]
    same, n, delta = answers.compare(rows, reference)
    assert (same, n) == (7, 10)
    assert delta[0] == pytest.approx(-100 * (1 + 15) / 15 / 10)
    assert delta[1] <= delta[0] <= delta[2]


def test_a_filing_answered_twice_counts_once_in_the_delta() -> None:
    reference: dict[str, tuple[int, str | None]] = {"f0": (FULL, "a"), "f1": (FULL, "b")}
    _, n, delta = answers.compare(
        [("f0", 0, None), ("f0", FULL, "a"), ("f1", FULL, "b")], reference
    )
    assert n == 3
    assert delta[0] == pytest.approx(-25.0)  # f0's mean is -50, f1's is 0


def test_the_table_needs_the_default_reference() -> None:
    with pytest.raises(ValueError, match="concurrency-1"):
        answers.table([closed("invariant", 1, REF)], [])
    text = answers.table(
        [closed("default", 1, REF), closed("default", 8, REF), closed("invariant", 1, REF)], []
    )
    assert "| vLLM default | 1 | reference |" in text
    assert "| vLLM default | 8 | 100.0% [" in text
    assert "Batch-invariant against default, both alone" in text


def test_a_closed_run_must_answer_every_filing(tmp_path: Path) -> None:
    run = tmp_path / "r"
    run.mkdir()
    (run / "run.json").write_text(json.dumps({"kind": "open", "environment": "measured"}))
    with pytest.raises(ValueError, match="not a closed run"):
        answers.extract(run, [])
