"""The windows follow their rules, are sealed once, and refuse to be edited."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pytest
from synthetic import ORIGIN, diurnal

from ballast.trace.windows import (
    HOUR_US,
    SealBroken,
    SealedHourRefused,
    choose,
    read,
    refuse_sealed,
    seal,
    tuning,
    write,
)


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


def test_tuning_hours_never_take_a_sealed_hour() -> None:
    arrivals = diurnal()
    sealed = seal(arrivals, source_sha256="ab" * 32, seed=5, sealed_on=dt.date(2026, 11, 7))
    tune = tuning(arrivals, sealed, source_sha256="ab" * 32, seed=6, chosen_on=dt.date(2026, 12, 3))
    sealed_starts = {w.start_us for w in sealed.windows}
    assert not sealed_starts & {w.start_us for w in tune.windows}
    # The busiest tuning hour is the busiest hour left once the sealed ones are struck out.
    counts = {
        s: int(((arrivals.t_us >= s) & (arrivals.t_us < s + HOUR_US)).sum())
        for s in range(ORIGIN, ORIGIN + 72 * HOUR_US, HOUR_US)
        if s not in sealed_starts
    }
    assert tune.window("busiest").arrivals == max(counts.values())
    with pytest.raises(ValueError, match="seed of their own"):
        tuning(arrivals, sealed, source_sha256="ab" * 32, seed=5, chosen_on=dt.date(2026, 12, 3))


def test_a_sealed_hour_is_refused_for_tuning() -> None:
    arrivals = diurnal()
    sealed = seal(arrivals, source_sha256="ab" * 32, seed=5, sealed_on=dt.date(2026, 11, 7))
    with pytest.raises(SealedHourRefused, match="overlaps the sealed"):
        refuse_sealed([sealed.window("ramp")], sealed)
    half = sealed.window("quiet").model_copy(
        update={
            "start_us": sealed.window("quiet").start_us + HOUR_US // 2,
            "end_us": sealed.window("quiet").end_us + HOUR_US // 2,
        }
    )
    with pytest.raises(SealedHourRefused):
        refuse_sealed([half], sealed)
