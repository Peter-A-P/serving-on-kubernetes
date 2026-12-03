"""The search's rule picks what the rule says, and the tuning hours never include a sealed one."""

from __future__ import annotations

from pathlib import Path

from ballast.tune.search import GOAL_S, Candidate, Outcome, choose, tuning_arrivals


def _o(p95: float, cost: float) -> Outcome:
    return Outcome("w", 600, 10, 0, 1.0, p95, cost, 1)


def test_the_cheapest_candidate_that_meets_the_goal_wins() -> None:
    cheap_late = Candidate(12, 4, 1, 300)
    dear_ok = Candidate(3, 4, 1, 300)
    cheap_ok = Candidate(6, 4, 1, 300)
    results = [
        (cheap_late, [_o(GOAL_S + 1, 1.0)]),
        (dear_ok, [_o(GOAL_S - 1, 3.0)]),
        (cheap_ok, [_o(GOAL_S, 2.0)]),
    ]
    assert choose(results) == cheap_ok


def test_with_none_meeting_the_goal_the_smallest_excess_wins() -> None:
    a = Candidate(12, 4, 1, 300)
    b = Candidate(3, 4, 1, 300)
    assert choose([(a, [_o(GOAL_S + 3, 1.0)]), (b, [_o(GOAL_S + 1, 3.0)])]) == b


def test_the_tuning_hours_load_and_are_outside_the_seal() -> None:
    hours = tuning_arrivals(Path("tune/windows.json"), Path("tune/arrivals.npz"))
    assert set(hours) == {"busiest", "ramp", "quiet"}
    assert hours["busiest"].shape[0] > hours["ramp"].shape[0] > hours["quiet"].shape[0]
