"""The three replay windows, chosen by rule and seed before the first measured run, and sealed.

A window cannot be picked after seeing which configuration it flatters, so the choice is a
function of the trace and a seed, written to a sealed file that is committed before any
measured replay (PLAN.md 2.3). The replay refuses a window that is not in the sealed file,
and refuses the sealed file if its digest does not match its content or if the trace it
names is not the trace on disk.

The rules, over whole UTC hours of the trace:

- **busiest**: the hour with the most arrivals. No seed needed; ties go to the earlier hour.
- **ramp**: an hour that climbs from quiet to busy. Candidates are the top tenth of hours
  by the ratio of their last quarter's arrivals to their first quarter's, among hours whose
  last quarter runs at or above the trace's median hourly rate; the seed picks one. (A fixed
  ratio was tried first and failed: no hour of the 2024 code trace doubles within itself,
  the steepest climbs 1.9 times, so the rule is relative to the trace.)
- **quiet**: a night hour. Candidates are the lowest tenth of hours by arrivals; the seed
  picks one.

No two windows may be the same hour. The rules are versioned; a change to them is a plan
amendment, as a change to the scaler's thresholds is.

**Tuning hours** (PLAN.md 2.6, amended 2026-11-22): the scaler is tuned on hours chosen by the
same three rules with the sealed hours struck out first, under another seed, and written to
`tune/windows.json`. `tuning` builds them; `refuse_sealed` is what the replay calls so that no
run outside the seal itself can touch a sealed hour.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Literal

import numpy as np
from numpy.typing import NDArray
from pydantic import BaseModel, ConfigDict

from ballast.trace.fetch import Arrivals

RULES_VERSION = 1
HOUR_US = 3_600_000_000
QUARTER_US = HOUR_US // 4

WindowName = Literal["busiest", "ramp", "quiet"]


class Window(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: WindowName
    start_us: int
    end_us: int
    start_utc: str
    arrivals: int
    mean_rate_per_s: float
    first_quarter: int
    last_quarter: int


class Sealed(BaseModel):
    model_config = ConfigDict(frozen=True)

    rules_version: int
    source: str
    source_sha256: str
    seed: int
    sealed_on: str
    hours_in_trace: int
    median_hourly_rate_per_s: float
    candidates: dict[str, int]
    windows: tuple[Window, ...]
    digest: str

    def window(self, name: str) -> Window:
        for w in self.windows:
            if w.name == name:
                return w
        raise KeyError(f"no sealed window named {name!r}")


class SealBroken(ValueError):
    """The sealed file has been edited, or names a different trace."""


def _utc(t_us: int) -> str:
    return dt.datetime.fromtimestamp(t_us / 1e6, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def whole_hours(arrivals: Arrivals) -> NDArray[np.int64]:
    """Start (us) of every UTC hour the trace touches, first to last.

    The 2024 files begin within a hundredth of a second of midnight and end within a tenth of
    a second of it, so every hour they touch is whole; a trace that starts or ends mid-hour
    has that hour counted short, which can only make it look quieter, so `choose` refuses
    a quiet candidate that is the first or last hour."""
    first = (int(arrivals.t_us[0]) // HOUR_US) * HOUR_US
    last = (int(arrivals.t_us[-1]) // HOUR_US) * HOUR_US
    return np.arange(first, last + HOUR_US, HOUR_US, dtype=np.int64)


def _counts(t_us: NDArray[np.int64], starts: NDArray[np.int64], width: int) -> NDArray[np.int64]:
    lo = np.searchsorted(t_us, starts, side="left")
    hi = np.searchsorted(t_us, starts + width, side="left")
    return (hi - lo).astype(np.int64)


def _window(name: WindowName, arrivals: Arrivals, start: int) -> Window:
    s = np.array([start], dtype=np.int64)
    n = int(_counts(arrivals.t_us, s, HOUR_US)[0])
    return Window(
        name=name,
        start_us=start,
        end_us=start + HOUR_US,
        start_utc=_utc(start),
        arrivals=n,
        mean_rate_per_s=round(n / 3600, 4),
        first_quarter=int(_counts(arrivals.t_us, s, QUARTER_US)[0]),
        last_quarter=int(_counts(arrivals.t_us, s + 3 * QUARTER_US, QUARTER_US)[0]),
    )


def choose(
    arrivals: Arrivals, seed: int, *, exclude: frozenset[int] = frozenset()
) -> tuple[list[Window], dict[str, int], float, int]:
    """Apply the rules. Returns the windows, candidate counts, median rate and hour count.

    `exclude` holds hour starts (us) no window may take: the sealed hours, when choosing the
    tuning hours. The median rate is still the whole trace's, so the rules mean the same."""
    hours = whole_hours(arrivals)
    if hours.shape[0] < 3:
        raise ValueError("the trace covers fewer than three whole hours")
    per_hour = _counts(arrivals.t_us, hours, HOUR_US)
    first_q = _counts(arrivals.t_us, hours, QUARTER_US)
    last_q = _counts(arrivals.t_us, hours + 3 * QUARTER_US, QUARTER_US)
    median_rate = float(np.median(per_hour)) / 3600
    allowed = ~np.isin(hours, np.fromiter(exclude, dtype=np.int64, count=len(exclude)))

    busiest = int(np.argmax(np.where(allowed, per_hour, -1)))
    rng = np.random.Generator(np.random.PCG64(seed))

    ratio = last_q / np.maximum(first_q, 1)
    eligible = (last_q / 900 >= median_rate) & allowed
    eligible[busiest] = False
    if not eligible.any():
        raise ValueError("no hour in the trace meets the ramp rule")
    ramp_ok = eligible & (ratio >= np.quantile(ratio[eligible], 0.90))
    ramp_idx = np.flatnonzero(ramp_ok)
    if ramp_idx.shape[0] == 0:
        raise ValueError("no hour in the trace meets the ramp rule")
    ramp = int(rng.choice(ramp_idx))

    cutoff = np.quantile(per_hour, 0.10)
    quiet_ok = (per_hour <= cutoff) & allowed
    quiet_ok[[busiest, ramp, 0, hours.shape[0] - 1]] = False
    quiet_idx = np.flatnonzero(quiet_ok)
    if quiet_idx.shape[0] == 0:
        raise ValueError("no hour in the trace meets the quiet rule")
    quiet = int(rng.choice(quiet_idx))

    windows = [
        _window("busiest", arrivals, int(hours[busiest])),
        _window("ramp", arrivals, int(hours[ramp])),
        _window("quiet", arrivals, int(hours[quiet])),
    ]
    candidates = {"busiest": 1, "ramp": int(ramp_idx.shape[0]), "quiet": int(quiet_idx.shape[0])}
    return windows, candidates, median_rate, int(hours.shape[0])


class SealedHourRefused(ValueError):
    """A run that is not the seal's own asked for a sealed hour."""


def tuning(
    arrivals: Arrivals, sealed: Sealed, *, source_sha256: str, seed: int, chosen_on: dt.date
) -> Sealed:
    """The tuning hours: the same rules, the sealed hours struck out, another seed."""
    if seed == sealed.seed:
        raise ValueError("the tuning hours take a seed of their own, not the seal's")
    exclude = frozenset(w.start_us for w in sealed.windows)
    windows, candidates, median_rate, hours = choose(arrivals, seed, exclude=exclude)
    payload: dict[str, object] = {
        "rules_version": RULES_VERSION,
        "source": arrivals.source,
        "source_sha256": source_sha256,
        "seed": seed,
        "sealed_on": chosen_on.isoformat(),
        "hours_in_trace": hours,
        "median_hourly_rate_per_s": round(median_rate, 4),
        "candidates": candidates,
        "windows": [w.model_dump() for w in windows],
    }
    payload["digest"] = _digest(payload)
    out = Sealed.model_validate(payload)
    refuse_sealed(out.windows, sealed)
    return out


def refuse_sealed(windows: tuple[Window, ...] | list[Window], sealed: Sealed) -> None:
    """Refuse any window that overlaps a sealed one."""
    for w in windows:
        for s in sealed.windows:
            if w.start_us < s.end_us and s.start_us < w.end_us:
                raise SealedHourRefused(
                    f"window {w.name} ({w.start_utc}) overlaps the sealed {s.name} window; "
                    "a sealed hour is replayed only from the seal, never for tuning"
                )


def _digest(payload: dict[str, object]) -> str:
    body = {k: v for k, v in payload.items() if k != "digest"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def seal(arrivals: Arrivals, *, source_sha256: str, seed: int, sealed_on: dt.date) -> Sealed:
    windows, candidates, median_rate, hours = choose(arrivals, seed)
    payload: dict[str, object] = {
        "rules_version": RULES_VERSION,
        "source": arrivals.source,
        "source_sha256": source_sha256,
        "seed": seed,
        "sealed_on": sealed_on.isoformat(),
        "hours_in_trace": hours,
        "median_hourly_rate_per_s": round(median_rate, 4),
        "candidates": candidates,
        "windows": [w.model_dump() for w in windows],
    }
    payload["digest"] = _digest(payload)
    return Sealed.model_validate(payload)


def write(sealed: Sealed, path: Path) -> None:
    if path.exists():
        raise FileExistsError(
            f"{path} exists; the windows are sealed once. Unsealing is a plan amendment: "
            "delete the file in the same commit that amends PLAN.md and says why"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sealed.model_dump(), indent=2) + "\n")


def read(path: Path, *, source_sha256: str | None = None) -> Sealed:
    """Read and verify a sealed file. `source_sha256`, when given, must match the seal's."""
    payload = json.loads(path.read_text())
    if _digest(payload) != payload.get("digest"):
        raise SealBroken(f"{path}: content does not match its digest; it has been edited")
    sealed = Sealed.model_validate(payload)
    if sealed.rules_version != RULES_VERSION:
        raise SealBroken(
            f"{path}: sealed under rules v{sealed.rules_version}, code is v{RULES_VERSION}"
        )
    if source_sha256 is not None and source_sha256 != sealed.source_sha256:
        raise SealBroken(f"{path}: sealed on trace {sealed.source_sha256}, given {source_sha256}")
    return sealed
