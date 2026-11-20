"""The scaler freeze: the chart's thresholds equal the sealed ones, a sealed file is tamper
evident, and a commit that changes a sealed file without amending the plan is caught."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
import yaml

from ballast import scaler


def test_the_chart_matches_the_seal() -> None:
    if not scaler.SEALED.exists():
        pytest.skip("the scaler is not frozen yet (PLAN.md 2.6); this test binds once it is")
    scaler.check()


def _values(tmp_path: Path, **override: object) -> Path:
    values = yaml.safe_load(scaler.VALUES.read_text(encoding="utf-8"))
    values["scaler"].update(override)
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    return path


def test_a_changed_threshold_breaks_the_freeze(tmp_path: Path) -> None:
    sealed = tmp_path / "scaler.json"
    scaler.seal(
        scaler.thresholds(_values(tmp_path)),
        sealed_on=dt.date(2026, 11, 20),
        basis="test",
        path=sealed,
    )
    scaler.check(_values(tmp_path), sealed)
    with pytest.raises(scaler.FreezeBroken, match="threshold"):
        scaler.check(_values(tmp_path, threshold=8), sealed)


def test_wiring_is_not_a_threshold(tmp_path: Path) -> None:
    sealed = tmp_path / "scaler.json"
    scaler.seal(
        scaler.thresholds(_values(tmp_path)),
        sealed_on=dt.date(2026, 11, 20),
        basis="t",
        path=sealed,
    )
    scaler.check(_values(tmp_path, enabled=True, prometheus={"address": "http://x"}), sealed)


def test_an_edited_seal_is_refused(tmp_path: Path) -> None:
    sealed = tmp_path / "scaler.json"
    scaler.seal(
        scaler.thresholds(_values(tmp_path)),
        sealed_on=dt.date(2026, 11, 20),
        basis="t",
        path=sealed,
    )
    data = json.loads(sealed.read_text())
    data["scaler"]["threshold"] = 99
    sealed.write_text(json.dumps(data))
    with pytest.raises(scaler.FreezeBroken, match="edited"):
        scaler.read(sealed)
    with pytest.raises(FileExistsError):
        scaler.seal({}, sealed_on=dt.date(2026, 11, 20), basis="t", path=sealed)


def test_a_sealed_file_changed_without_the_plan_is_caught() -> None:
    commits = [
        ("a1", ["seal/scaler.json", "PLAN.md"]),
        ("b2", ["seal/scaler.json", "deploy/helm/ballast/values.yaml"]),
        ("c3", ["seal/windows.json"]),
        ("d4", ["ballast/cli.py"]),
    ]
    assert scaler.unamended(commits) == ["b2", "c3"]
