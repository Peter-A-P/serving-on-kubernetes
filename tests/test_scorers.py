"""The scorer table: the trees Triton serves are the trees the export holds, a served model that
scores differently is refused, and the arithmetic behind the price is known."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import treelite

from ballast.scorers import bench, models

SCORER = models.SCORERS["transfer-fraud"]


@pytest.fixture(scope="module")
def data() -> bytes:
    return models.load(SCORER, Path("unused"))


@pytest.fixture(scope="module")
def ensemble(data: bytes) -> models.Ensemble:
    return models.parse(data)


def test_the_converted_trees_score_as_the_export_does(
    data: bytes, ensemble: models.Ensemble
) -> None:
    """Read back by the library FIL reads them with. The rows sit on the split thresholds and
    just below them, where a wrong comparison or a rounded threshold would show first."""
    x = models.inputs(ensemble, 2000)
    want = bench.onnx_scorer(data)(x)
    model = treelite.frontend.from_xgboost_json(models.xgboost_json(ensemble))
    got = np.asarray(treelite.gtil.predict(model, x), dtype=np.float32).reshape(-1)
    assert bench.check_parity(want, got, "treelite") < 1e-5
    assert want.std() > 0.01, "the rows all fall the same way; they test nothing"


def test_a_changed_leaf_is_caught(data: bytes, ensemble: models.Ensemble) -> None:
    x = models.inputs(ensemble, 2000)
    first = ensemble.trees[0]
    bent = models.Tree(first.left, first.right, first.feature, [v + 0.5 for v in first.value])
    wrong = models.Ensemble(ensemble.features, ensemble.base_logit, [bent, *ensemble.trees[1:]])
    model = treelite.frontend.from_xgboost_json(models.xgboost_json(wrong))
    got = np.asarray(treelite.gtil.predict(model, x), dtype=np.float32).reshape(-1)
    with pytest.raises(bench.ScoresDiffer, match="differs by"):
        bench.check_parity(bench.onnx_scorer(data)(x), got, "bent")


def test_nan_scores_are_refused() -> None:
    with pytest.raises(bench.ScoresDiffer):
        bench.check_parity(np.zeros(2, np.float32), np.array([0, np.nan], np.float32), "nan")


def test_other_bytes_are_refused(tmp_path: Path) -> None:
    remote = models.SCORERS["card-risk"]
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"x"))
    )
    with pytest.raises(models.ScorerChanged):
        models.load(remote, tmp_path, client)
    assert not list(tmp_path.iterdir()), "bytes that failed the check were kept"


def test_the_rows_are_the_same_every_time(ensemble: models.Ensemble) -> None:
    assert np.array_equal(models.inputs(ensemble, 50), models.inputs(ensemble, 50))


def test_a_triton_call_round_trips() -> None:
    x = np.arange(6, dtype=np.float32).reshape(2, 3)

    def server(request: httpx.Request) -> httpx.Response:
        n = int(request.headers["inference-header-content-length"])
        head = json.loads(request.content[:n])["inputs"][0]
        rows = np.frombuffer(request.content[n:], np.float32).reshape(head["shape"])
        assert head["parameters"]["binary_data_size"] == rows.nbytes
        scores = rows.sum(axis=1).tobytes()
        out = json.dumps(
            {"outputs": [{"name": "output__0", "shape": [2, 1], "datatype": "FP32"}]}
        ).encode()
        return httpx.Response(
            200, content=out + scores, headers={"inference-header-content-length": str(len(out))}
        )

    client = httpx.Client(transport=httpx.MockTransport(server))
    got = bench.triton_scorer(client, "http://t:8000", "m")(x)
    assert got.tolist() == [3.0, 12.0]


def test_the_rate_is_rows_over_time() -> None:
    now = 0

    def clock() -> int:
        return now

    def score(x: models.Rows) -> models.Rows:
        nonlocal now
        now += 2_000_000  # 2 ms a call
        return x[:, 0]

    blocks = bench.time_cell(score, np.zeros((100, 1), np.float32), 10, seconds=1, clock=clock)
    assert len(blocks) == bench.BLOCKS
    assert {b["p50_ms"] for b in blocks} == {2.0}
    assert {b["per_s"] for b in blocks} == {5000.0}


def test_a_known_price() -> None:
    # 1,000 scores a second for a million scores is 1,000 s of a US$3.60 machine: US$1.
    assert bench.usd_per_million(1000, 3.6) == pytest.approx(1.0)


def _run(**over: Any) -> dict[str, Any]:
    block = {"calls": 10, "p50_ms": 0.5, "p99_ms": 0.9, "per_s": 1000.0}
    cell = {"scorer": "transfer-fraud", "batch": 1, "max_difference": 0.0, "blocks": [block] * 20}
    return {
        "run_id": "r",
        "environment": "measured",
        "started_at_utc": "2026-12-30T00:00:00",
        "instance_type": "t3.large",
        "usd_per_hour": 3.6,
        "prices_read_on": "2026-12-30",
        "region": "us-east-1",
        "cells": [{**cell, "arm": a} for a in ("onnxruntime", "triton-cpu")],
        **over,
    }


def test_the_table_prices_the_cpu_and_leaves_the_control_unpriced() -> None:
    text = bench.table([_run()])
    rows = [line for line in text.splitlines() if line.startswith("| 17's")]
    assert rows[0].endswith("| 1.00 [1.00, 1.00] |")
    assert rows[1].endswith("| not priced |")
    assert "too few calls" in rows[0], "a p99 over ten calls is the slowest call, not a p99"


def test_development_runs_and_repeats_are_refused() -> None:
    with pytest.raises(ValueError, match="only measured"):
        bench.table([_run(environment="development")])
    with pytest.raises(ValueError, match="twice"):
        bench.table([_run(), _run()])


def test_triton_gets_one_model_per_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "SCORERS", {SCORER.name: SCORER})
    names = models.write_repository(tmp_path, tmp_path, ("cpu", "gpu"), 1024)
    assert names == ["transfer-fraud-cpu", "transfer-fraud-gpu"]
    config = (tmp_path / names[1] / "config.pbtxt").read_text(encoding="utf-8")
    assert re.search(r"dims: \[ 49 \]", config) and "KIND_GPU" in config
    assert (tmp_path / names[1] / "1" / "xgboost.json").is_file()
