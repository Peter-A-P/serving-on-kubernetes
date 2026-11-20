"""The committed extract gives the same schedule as the full trace, and refuses to be edited
or read against another seal."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pytest
from synthetic import diurnal

from ballast.replay.schedule import build
from ballast.trace import extract
from ballast.trace.fetch import Arrivals
from ballast.trace.mapping import FilingSet
from ballast.trace.windows import Sealed, seal

FILINGS = FilingSet([f"f{i:03d}" for i in range(50)])


def _sealed(seed: int = 5) -> tuple[Arrivals, Sealed]:
    arrivals = diurnal()
    return arrivals, seal(
        arrivals, source_sha256="ab" * 32, seed=seed, sealed_on=dt.date(2026, 11, 7)
    )


def test_extract_schedules_match_the_full_trace(tmp_path: Path) -> None:
    arrivals, sealed = _sealed()
    path = extract.write(extract.cut(arrivals, sealed), sealed, tmp_path / "arrivals.npz")
    small = extract.read(path, sealed)
    assert len(small) == sum(w.arrivals for w in sealed.windows)
    for w in sealed.windows:
        full = build(arrivals, w, p=0.3, seed=11, filings=FILINGS)
        cut = build(small, w, p=0.3, seed=11, filings=FILINGS)
        assert full == cut


def test_an_edited_extract_is_refused(tmp_path: Path) -> None:
    arrivals, sealed = _sealed()
    path = extract.write(extract.cut(arrivals, sealed), sealed, tmp_path / "arrivals.npz")
    with np.load(path) as z:
        t = z["t_us"].copy()
        ctx, gen = z["context_tokens"], z["generated_tokens"]
    t[10] += 1_000_000  # move one arrival by a second
    with path.open("wb") as fh:
        np.savez_compressed(fh, t_us=t, context_tokens=ctx, generated_tokens=gen)
    with pytest.raises(extract.ExtractBroken, match="edited"):
        extract.read(path, sealed)


def test_another_seal_is_refused(tmp_path: Path) -> None:
    arrivals, sealed = _sealed(seed=5)
    path = extract.write(extract.cut(arrivals, sealed), sealed, tmp_path / "arrivals.npz")
    _, other = _sealed(seed=6)
    with pytest.raises(extract.ExtractBroken, match="different seal"):
        extract.read(path, other)


def test_written_once(tmp_path: Path) -> None:
    arrivals, sealed = _sealed()
    path = extract.write(extract.cut(arrivals, sealed), sealed, tmp_path / "arrivals.npz")
    with pytest.raises(FileExistsError):
        extract.write(extract.cut(arrivals, sealed), sealed, path)
    meta = json.loads(path.with_suffix(".json").read_text())
    assert meta["windows"] == {w.name: w.arrivals for w in sealed.windows}
