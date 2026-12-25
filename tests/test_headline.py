"""The headline: a measured run graded and costed into a record, and the table made from it."""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

import pytest
from smallprint.data.build import SplitItem
from test_cost import LEDGER, PRICES, T0
from test_grade import ITEM, ITEMS, record, truth

from ballast import cost, headline


def run_dir(tmp_path: Path, *, environment: str = "measured", fail_every: int = 4) -> Path:
    run = tmp_path / "c-busiest-1"
    run.mkdir()
    answer = json.dumps(truth())
    recs = []
    for i in range(240):  # one request every 15 s through the hour
        r = record(answer, ok=i % fail_every != 0)
        recs.append(
            r.model_copy(
                update={
                    "request_id": f"r{i}",
                    "scheduled_s": 15.0 * i,
                    "sent_s": 15.0 * i,
                    "done_s": 15.0 * i + 3.0,
                }
            )
        )
    (run / "records.jsonl").write_text("".join(r.model_dump_json() + "\n" for r in recs))
    (run / "run.json").write_text(
        json.dumps(
            {
                "run_id": "c-busiest-1",
                "configuration": "C",
                "window": "busiest",
                "p": 0.03,
                "seed": 20261107,
                "seal_digest": "d",
                "requests": len(recs),
                "environment": environment,
            }
        )
    )
    (run / "result.json").write_text(
        json.dumps(
            {
                "started_at_utc": T0.isoformat(),
                "max_send_lag_s": 0.01,
                "peak_in_flight": 2,
                "pool_bound": False,
            }
        )
    )
    (run / "nodes.jsonl").write_text("".join(json.dumps(s) + "\n" for s in LEDGER))
    return run


def test_a_run_is_graded_and_costed(tmp_path: Path) -> None:
    rec = headline.extract(run_dir(tmp_path), PRICES, ITEMS)
    assert rec["requests"] == 240 and rec["failed"] == 60
    assert sum(o[2] for o in rec["outcomes"]) == 180
    assert rec["outcomes"][0][1] is None  # the failed one never finished
    assert rec["cost"]["usd"] == pytest.approx(
        cost.billed(
            cost.spans(LEDGER), PRICES, configuration="C", start=T0, end=T0 + dt.timedelta(hours=1)
        ).usd
    )
    assert rec["instance_types"] == ["g6.xlarge"]


def _as_a(run: Path, pods: list[dict[str, object]]) -> Path:
    header = json.loads((run / "run.json").read_text())
    (run / "run.json").write_text(json.dumps({**header, "configuration": "A"}))
    (run / "nodes.jsonl").write_text(
        "".join(json.dumps({**s, "pods": pods}) + "\n" for s in LEDGER)
    )
    return run


def test_a_pays_for_its_machine_and_not_for_one_left_idle(tmp_path: Path) -> None:
    # The ledger's spot node is up for a quarter hour and never holds A's server.
    run = _as_a(run_dir(tmp_path), [{"name": "s", "node": "od", "ready": True}])
    rec = headline.extract(run, PRICES, ITEMS)
    assert rec["cost"]["gpu_hours"] == {"on-demand": pytest.approx(1.0)}
    assert rec["cost"]["usd"] == pytest.approx(0.8048 + 0.005 + 0.01)


def test_a_run_whose_server_the_ledger_never_saw_ready_is_refused(tmp_path: Path) -> None:
    run = _as_a(run_dir(tmp_path), [{"name": "s", "node": "od", "ready": False}])
    with pytest.raises(ValueError, match="ready server"):
        headline.extract(run, PRICES, ITEMS)


def test_a_development_run_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="development"):
        headline.extract(run_dir(tmp_path, environment="development"), PRICES, ITEMS)


def test_the_cell_counts_failures_as_wrong_and_never_finished(tmp_path: Path) -> None:
    rec = headline.extract(run_dir(tmp_path), PRICES, ITEMS)
    per, share, p50, p95, _p99, inside = headline.cell_stats([rec], reps=200)
    assert per[0] == pytest.approx(1000 * rec["cost"]["usd"] / 180)
    assert share[0] == pytest.approx(0.75)
    assert p50[0] == pytest.approx(3.0)
    assert math.isinf(p95[0])  # a quarter failed, so the 95th percentile never finished
    assert inside[0] == pytest.approx(0.75)
    assert per[1] <= per[0] <= per[2]


def test_the_table_names_its_rows_and_caption(tmp_path: Path) -> None:
    rec = headline.extract(run_dir(tmp_path), PRICES, ITEMS)
    text = headline.table([rec])
    assert "C, replicas and nodes scaled on the queue | busiest | 0.03 | 1 | 240 | 60 |" in text
    assert "p 0.03" in text and "g6.xlarge in us-east-1" in text
    with pytest.raises(ValueError):
        headline.table([])


def test_a_filing_from_elsewhere_is_refused(tmp_path: Path) -> None:
    other = [
        SplitItem.model_validate(i.model_dump()) for i in ITEMS if i.item.item_id != ITEM.item_id
    ]
    with pytest.raises(ValueError, match="not a test filing"):
        headline.extract(run_dir(tmp_path), PRICES, other)
