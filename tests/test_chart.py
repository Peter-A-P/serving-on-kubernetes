"""The scaler freeze: the chart's thresholds equal the sealed ones, a sealed file is tamper
evident, and a commit that changes a sealed file without amending the plan is caught."""

from __future__ import annotations

import datetime as dt
import json
import re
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


def test_the_rollout_limit_is_not_shorter_than_the_wait_to_open() -> None:
    """The shorter of the two ends a session's open. On 2026-12-25 the chart's 30 minutes cut
    off a 50-minute wait while EC2 was still refusing a GPU machine."""
    up = Path("deploy/eks/up.sh").read_text(encoding="utf-8")
    waits = re.findall(r"--wait --timeout (\d+)m", up)
    assert len(waits) == 1
    values = yaml.safe_load(scaler.VALUES.read_text(encoding="utf-8"))
    assert values["server"]["progressDeadlineSeconds"] >= int(waits[0]) * 60
