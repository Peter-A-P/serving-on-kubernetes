"""The reclaim schedule, sealed before the first reclaim run (PLAN.md 2.9).

What every run replays, when the notice is sent, which node gets it, and the order the arms
run in each session, fixed in `seal/reclaim.json` before any of them is measured, so neither
the time of the reclaim nor the order of the arms is chosen after seeing a result. A change to
the file is a plan amendment (`ballast amendments`).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import random
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SEALED = Path("seal/reclaim.json")
ARMS = ("none", "handler", "spare", "both")
#: Which arms have Karpenter's interruption handler, and which the warm spare.
HANDLER = frozenset({"handler", "both"})
SPARE = frozenset({"spare", "both"})
TARGET_RULE = (
    "the spot node of the serve-gpu pool that holds a ready scaled replica, the oldest by "
    "creation if several; none, and the run is kept but not counted as a reclaim"
)


class ScheduleBroken(ValueError):
    """The sealed schedule was edited, or a run asks for something it does not hold."""


def _digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def plan(*, seed: int, runs_per_arm: int) -> list[list[str]]:
    """Each session runs every arm once, in an order drawn from `seed`."""
    rng = random.Random(seed)
    sessions = []
    for _ in range(runs_per_arm):
        order = list(ARMS)
        rng.shuffle(order)
        sessions.append(order)
    return sessions


def seal(
    *,
    sealed_on: dt.date,
    window: str,
    p: float,
    replay_seed: int,
    notice_at_s: float,
    compare_s: float,
    order_seed: int,
    runs_per_arm: int,
    path: Path = SEALED,
) -> dict[str, Any]:
    if path.exists():
        raise FileExistsError(f"{path} exists; a change to it is a plan amendment, by hand")
    payload = {
        "sealed_on": sealed_on.isoformat(),
        "configuration": "C",
        "window": window,
        "p": p,
        "replay_seed": replay_seed,
        "notice_at_s": notice_at_s,
        # Failures and latency are compared over this many seconds before and after the notice.
        "compare_s": compare_s,
        "notice": "AWS FIS aws:ec2:send-spot-instance-interruptions, durationBeforeInterruption PT2M",
        "target": TARGET_RULE,
        "arms": list(ARMS),
        "order_seed": order_seed,
        "sessions": plan(seed=order_seed, runs_per_arm=runs_per_arm),
    }
    out = {**payload, "digest": _digest(payload)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out


def read(path: Path = SEALED) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    payload = {k: v for k, v in data.items() if k != "digest"}
    if _digest(payload) != data.get("digest"):
        raise ScheduleBroken(f"{path} does not match its digest; it was edited")
    return data


def rerun_arms(session: int, arms: Sequence[str], path: Path = SEALED) -> list[str]:
    """Arms of session `session` to run again (PLAN.md 2.9: a run that does not count is run
    again), in the session's sealed order whatever order they are given in. An arm the session
    does not have, or one named twice, is refused."""
    order = session_arms(session, path)
    unknown = [a for a in arms if a not in order]
    if unknown or len(set(arms)) != len(arms) or not arms:
        raise ScheduleBroken(f"session {session} has arms {order}; cannot run again {list(arms)}")
    return [a for a in order if a in arms]


def session_arms(session: int, path: Path = SEALED, *, part: int = 0) -> list[str]:
    """The arms of reclaim session `session` (1-based), in their sealed order. Four hours of
    replay do not fit in one session lock, so `part` 1 or 2 is the first or second two, run in
    two locks one after the other; 0 is all four."""
    sessions: list[list[str]] = read(path)["sessions"]
    if not 1 <= session <= len(sessions):
        raise ScheduleBroken(f"the schedule has sessions 1 to {len(sessions)}, not {session}")
    arms = sessions[session - 1]
    if part == 0:
        return arms
    if part not in (1, 2):
        raise ScheduleBroken(f"part is 0, 1 or 2, not {part}")
    half = len(arms) // 2
    return arms[:half] if part == 1 else arms[half:]
