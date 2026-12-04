"""The README's tables come from committed records: rendered with intervals, failures counted,
and written only between their markers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_timeline import _bundle

from ballast import report


def _record(arm: str, total: float, capacity: float = 0.0) -> dict[str, Any]:
    r = {
        "arm": arm,
        "date": "2026-12-04",
        "instance_type": "g6.xlarge",
        "region": "us-east-1",
        "total_s": total,
        "capacity_s": capacity,
        "ready_s": total - capacity,
    }
    for _, f in report.COLUMNS:
        r.setdefault(f, 1.0)
    return r


def test_a_bundle_becomes_a_record_without_the_bundles_internals(tmp_path: Path) -> None:
    b = _bundle()
    (tmp_path / "s3-1796378400.json").write_text(json.dumps(b))
    [r] = report.coldstart_extract([tmp_path / "s3-1796378400.json"])
    assert (r["arm"], r["date"], r["region"]) == ("s3", "2026-12-04", "us-east-1")
    assert r["ready_s"] == pytest.approx(r["total_s"] - r["capacity_s"])
    assert "pod" not in r and "logs" not in r


def test_a_failed_start_is_a_record_and_is_counted() -> None:
    failed = report.coldstart_record({"arm": "baked", "failed": "not ready after 2700 s"}, "x")
    table = report.coldstart_table([_record("baked", 500), _record("baked", 600), failed])
    row = next(line for line in table.splitlines() if line.startswith("| Baked"))
    assert row.startswith("| Baked machine image | 2 | 1 |")


def test_every_number_carries_its_interval() -> None:
    table = report.coldstart_table([_record("hub", t) for t in (700, 710, 720, 730, 740)])
    row = next(line for line in table.splitlines() if line.startswith("| Hugging Face hub"))
    assert "720 [" in row
    assert "| 1.0 [1.0, 1.0] |" in row  # under ten seconds keeps its decimal
    assert "g6.xlarge in us-east-1" in table


def test_a_bundle_seen_twice_is_refused(tmp_path: Path) -> None:
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "hub-1.json").write_text(json.dumps(_bundle()))
    with pytest.raises(ValueError, match="twice"):
        report.coldstart_extract([tmp_path / "a" / "hub-1.json", tmp_path / "b" / "hub-1.json"])


def test_fill_writes_only_between_the_markers() -> None:
    text = "before\n<!-- report:coldstart -->\nold\n<!-- /report:coldstart -->\nafter\n"
    out = report.fill(text, "coldstart", "new")
    assert out == "before\n<!-- report:coldstart -->\nnew\n<!-- /report:coldstart -->\nafter\n"
    with pytest.raises(report.MarkerMissing):
        report.fill("no markers", "coldstart", "new")


def test_the_readme_is_what_the_report_makes() -> None:
    """Nobody edits the cold-start table by hand: `ballast report` must leave the README as is."""
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    records = report.read_records(root / "results" / "coldstart.jsonl")
    assert report.fill(readme, "coldstart", report.coldstart_table(records)) == readme
