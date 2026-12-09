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


# --- reclaims ---------------------------------------------------------------------------

SEAL = {
    "configuration": "C",
    "window": "ramp",
    "p": 0.03,
    "notice_at_s": 1200.0,
    "compare_s": 900.0,
}


def _reclaim_run(root: Path, name: str, *, notice: bool, ok_after: bool = True) -> Path:
    run = root / name
    (run / "replay").mkdir(parents=True)
    arm = name.split("-")[2]
    (run / "arm.json").write_text(json.dumps({"arm": arm, "session": "1", "run": name}))
    claim = {"metadata": {"labels": {"node.kubernetes.io/instance-type": "g6.xlarge"}}}
    (run / "nodeclaims.json").write_text(json.dumps({"items": [claim]}))
    (run / "replay" / "result.json").write_text(
        json.dumps({"started_at_utc": "2026-12-06T01:00:00+00:00"})
    )
    t0 = 1_796_518_800.0  # 2026-12-06T01:00:00Z
    recs = [{"sent_s": 1000.0 + i, "done_s": 1005.0 + i, "ok": True} for i in range(100)]
    recs += [{"sent_s": 1300.0 + i, "done_s": 1305.0 + i, "ok": ok_after} for i in range(100)]
    (run / "replay" / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    samples = [{"t": t0 + 1100, "scaled_ready": 1, "spare_ready": 0}]
    samples += [{"t": t0 + 1300, "scaled_ready": 0, "spare_ready": 0}]
    samples += [{"t": t0 + 1900, "scaled_ready": 1, "spare_ready": 0}]
    (run / "capacity.jsonl").write_text("".join(json.dumps(s) + "\n" for s in samples))
    kill: dict[str, Any] = {"instance_id": "i-1", "zone": "us-east-1b"}
    if notice:
        kill["notice_unix"] = t0 + 1200
    else:
        kill = {"skipped": "no ready spot node holding a scaled replica at the sealed moment"}
    (run / "kill.json").write_text(json.dumps(kill))
    ends = {"i-1": "Client.UserInitiatedShutdown", "i-7": "Server.SpotInstanceTermination"}
    (run / "instances.json").write_text(json.dumps(ends))
    return run


def test_a_reclaim_run_becomes_a_record_and_a_failed_p95_is_null(tmp_path: Path) -> None:
    run = _reclaim_run(tmp_path, "reclaim-11-handler", notice=True, ok_after=False)
    r = report.reclaim_record(run, span_s=900)
    assert (r["run"], r["arm"], r["reclaim"], r["region"]) == ("11", "handler", True, "us-east-1")
    assert (r["sent_after"], r["failed_after"], r["sent_before"]) == (100, 100, 100)
    assert r["seconds_to_full"] == 700 and r["p95_after_s"] is None
    assert r["unplanned"] == ["i-7"]
    json.dumps(r, allow_nan=False)  # the record is strict JSON


def test_a_run_that_was_not_a_reclaim_is_a_record_with_its_reason(tmp_path: Path) -> None:
    run = _reclaim_run(tmp_path, "reclaim-12-spare", notice=False)
    r = report.reclaim_record(run, span_s=900)
    assert r["reclaim"] is False
    assert r["reasons"] == [
        "no notice: no ready spot node holding a scaled replica at the sealed moment"
    ]
    assert r["unplanned"] == ["i-7"]


def test_the_reclaim_table_counts_every_run_and_shows_never_as_inf(tmp_path: Path) -> None:
    records = [
        report.reclaim_record(_reclaim_run(tmp_path, n, notice=k, ok_after=o), span_s=900)
        for n, k, o in [
            ("reclaim-1-handler", True, False),
            ("reclaim-2-handler", True, False),
            ("reclaim-3-handler", False, True),
            ("reclaim-4-spare", True, True),
        ]
    ]
    table = report.reclaim_table(records, SEAL)
    row = next(x for x in table.splitlines() if x.startswith("| Handler only"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[1:3] == ["2", "1"]
    assert cells[5].startswith("200 of 200, 100%")
    assert cells[8] == "inf [inf, inf]"
    assert cells[9] == "3"  # an unplanned reclaim in every run of the arm, kept
    spare = next(x for x in table.splitlines() if x.startswith("| Spare only"))
    assert "(one run)" in spare
    assert "| Neither | 0 | 0 |" in table


def test_the_readme_reclaim_table_is_what_the_report_makes() -> None:
    from ballast.reclaim import schedule

    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    records = report.read_records(root / "results" / "reclaim.jsonl")
    assert report.fill(readme, "reclaim", report.reclaim_table(records, schedule.read())) == readme


def test_a_spare_in_an_arm_without_one_spoils_the_run_and_it_is_not_counted(
    tmp_path: Path,
) -> None:
    # 2026-12-08: a failed both arm left its spare, which came up during the none arm after it.
    run = _reclaim_run(tmp_path, "reclaim-13-none", notice=True)
    cap = run / "capacity.jsonl"
    lines = cap.read_text().splitlines()
    late = json.loads(lines[-1]) | {"spare_ready": 1}
    cap.write_text("\n".join([*lines, json.dumps(late)]) + "\n")
    r = report.reclaim_record(run, span_s=900)
    assert r["reclaim"] is True
    assert r["reasons"] == ["a spare replica was ready although the arm has none"]
    row = next(x for x in report.reclaim_table([r], SEAL).splitlines() if "| Neither" in x)
    assert row.startswith("| Neither | 0 | 1 |")


def test_a_spare_on_the_larger_machine_is_named_in_the_caption(tmp_path: Path) -> None:
    # PLAN.md 2.9, amended 2026-12-08: the spare may take a g6.2xlarge; the caption says so.
    r = report.reclaim_record(_reclaim_run(tmp_path, "reclaim-14-spare", notice=True), span_s=900)
    plain = report.reclaim_table([r], SEAL)
    assert "g6.2xlarge" not in plain
    wider = report.reclaim_table([r | {"instance_types": ["g6.2xlarge", "g6.xlarge"]}], SEAL)
    assert "g6.2xlarge, g6.xlarge (the spare on a g6.2xlarge, the same L4," in wider
