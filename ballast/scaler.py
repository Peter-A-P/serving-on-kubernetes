"""The scaler freeze (PLAN.md 2.6 and section 4, "The scaler freeze").

Configuration C's thresholds are chosen before the first measured replay and written to
`seal/scaler.json`, so the scaler is never tuned on the windows it is scored on. Two checks
hold it:

- `tests/test_chart.py`: the scaler block in `deploy/helm/ballast/values.yaml` equals the
  sealed one, field for field.
- `ballast amendments` (run in CI over every pushed commit): a commit that changes or removes
  a sealed file (`seal/scaler.json`, `seal/windows.json`, `seal/reclaim.json`) must also
  touch PLAN.md, so a change
  to a frozen choice is always a plan amendment with its reason in the commit message. Adding
  the file is the freeze itself and needs no amendment.

The values a seal carries are what decides when C scales; the Prometheus address and the
`enabled` switch are wiring, not thresholds, and are left out.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

SEALED = Path("seal/scaler.json")
VALUES = Path("deploy/helm/ballast/values.yaml")
#: Not thresholds: wiring that may change without a plan amendment.
WIRING = frozenset({"enabled", "prometheus"})
#: Files whose every change is a plan amendment.
AMENDMENT_FILES = ("seal/scaler.json", "seal/windows.json", "seal/reclaim.json")


class FreezeBroken(ValueError):
    """The chart's scaler differs from the seal, or the seal was edited."""


def thresholds(values_path: Path = VALUES) -> dict[str, Any]:
    """The scaler's thresholds as the chart has them."""
    values = yaml.safe_load(values_path.read_text(encoding="utf-8"))
    return {k: v for k, v in values["scaler"].items() if k not in WIRING}


def _digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def seal(
    values: Mapping[str, Any], *, sealed_on: dt.date, basis: str, path: Path = SEALED
) -> dict[str, Any]:
    """Write the seal once. `basis` says what the thresholds were tuned on, in one line."""
    if path.exists():
        raise FileExistsError(f"{path} exists; a change to it is a plan amendment, by hand")
    payload = {"sealed_on": sealed_on.isoformat(), "basis": basis, "scaler": dict(values)}
    out = {**payload, "digest": _digest(payload)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out


def read(path: Path = SEALED) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    payload = {k: v for k, v in data.items() if k != "digest"}
    if _digest(payload) != data.get("digest"):
        raise FreezeBroken(f"{path} does not match its digest; it was edited")
    return data


def check(values_path: Path = VALUES, sealed_path: Path = SEALED) -> None:
    sealed = read(sealed_path)["scaler"]
    chart = thresholds(values_path)
    if chart != sealed:
        diff = {
            k: (sealed.get(k), chart.get(k))
            for k in sorted(set(sealed) | set(chart))
            if sealed.get(k) != chart.get(k)
        }
        raise FreezeBroken(f"chart scaler differs from the seal (sealed, chart): {diff}")


def unamended(commits: Iterable[tuple[str, Iterable[str]]]) -> list[str]:
    """The commits that touch a sealed file without touching PLAN.md."""
    bad: list[str] = []
    for sha, files in commits:
        names = set(files)
        if names & set(AMENDMENT_FILES) and "PLAN.md" not in names:
            bad.append(sha)
    return bad
