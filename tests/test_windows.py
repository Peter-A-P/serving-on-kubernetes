"""The windows follow their rules, are sealed once, and refuse to be edited."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pytest
from synthetic import ORIGIN, diurnal

from ballast.trace.windows import HOUR_US, SealBroken, choose, read, seal, write


def test_rules_hold() -> None:
    arrivals = diurnal()
    windows, candidates, median_rate, hours = choose(arrivals, seed=1)
    by = {w.name: w for w in windows}
    assert hours == 72
    starts = [w.start_us for w in windows]
    assert len(set(starts)) == 3
    counts = [
        int(((arrivals.t_us >= s) & (arrivals.t_us < s + HOUR_US)).sum())
        for s in range(ORIGIN, ORIGIN + 72 * HOUR_US, HOUR_US)
    ]
    assert by["busiest"].arrivals == max(counts)
    assert by["ramp"].last_quarter > 1.2 * by["ramp"].first_quarter
    assert by["ramp"].last_quarter / 900 >= median_rate
    assert by["quiet"].arrivals <= np.quantile(counts, 0.10)
    assert candidates["ramp"] >= 1 and candidates["quiet"] >= 1


def test_seed_decides_and_is_reproducible() -> None:
    arrivals = diurnal()
    a, *_ = choose(arrivals, seed=1)
    b, *_ = choose(arrivals, seed=1)
    assert a == b


def test_sealed_once_and_tamper_evident(tmp_path: Path) -> None:
    arrivals = diurnal()
    sealed = seal(arrivals, source_sha256="ab" * 32, seed=5, sealed_on=dt.date(2026, 11, 7))
    path = tmp_path / "windows.json"
    write(sealed, path)
    assert read(path, source_sha256="ab" * 32) == sealed
    with pytest.raises(FileExistsError):
        write(sealed, path)
    with pytest.raises(SealBroken):
        read(path, source_sha256="cd" * 32)
    payload = json.loads(path.read_text())
    payload["windows"][0]["start_us"] += HOUR_US
    path.write_text(json.dumps(payload))
    with pytest.raises(SealBroken):
        read(path)
