"""The break-even curve: the crossing is found where the costs cross, and never invented."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from ballast import breakeven, headline, report


def run(conf: str, p: float, n: int, usd: float, *, right: int = 2, **over: Any) -> dict[str, Any]:
    """An hour of `n` evenly spaced requests; one in `right` is correct, each took 3 s."""
    return {
        "configuration": conf,
        "window": "busiest",
        "p": p,
        "seed": 1,
        "requests": n,
        "region": "us-east-1",
        "instance_types": ["g6.xlarge"],
        "started_at_utc": "2026-12-25T00:00:00+00:00",
        "prices_read_on": "2026-12-25",
        "cost": {"usd": usd},
        "outcomes": [[3600 * i / n, 3.0, int(i % right == 0), 0, "f", "h"] for i in range(n)],
        **over,
    }


def test_the_crossing_is_where_the_lines_meet() -> None:
    # Half as dear at 4/s, twice as dear at 1/s: equal halfway between on a log axis, 2/s.
    assert breakeven.crossing([1.0, 4.0], [2.0, 0.5]) == pytest.approx(2.0)
    # Given in any order.
    assert breakeven.crossing([4.0, 1.0], [0.5, 2.0]) == pytest.approx(2.0)


def test_no_crossing_is_not_a_number() -> None:
    assert math.isinf(breakeven.crossing([1.0, 4.0], [3.0, 2.0]))
    assert breakeven.crossing([1.0, 4.0], [0.9, 0.5]) == 0.0
    # Cheaper only in the middle: at the top one machine wins, so no rate above which C does.
    assert math.isinf(breakeven.crossing([1.0, 2.0, 4.0], [2.0, 0.5, 2.0]))


def test_a_known_curve_gives_its_crossing() -> None:
    f = breakeven.fit(
        [
            run("A", 0.01, 1200, 1.0),
            run("C", 0.01, 1200, 2.0),
            run("A", 0.04, 4800, 2.0),
            run("C", 0.04, 4800, 1.0),
        ],
        reps=50,
    )
    assert f.crossing is not None
    assert f.crossing[0] == pytest.approx(math.sqrt(1200 * 4800) / 3600)
    assert "above 0.67 requests a second" in breakeven.verdict(f)


def test_a_pair_that_differs_only_in_its_bill_has_no_spread() -> None:
    """The windows are drawn for both sides at once: traffic they share cannot widen the ratio."""
    a, c = run("A", 0.01, 1200, 1.0, right=7), run("C", 0.01, 1200, 2.0, right=7)
    f = breakeven.fit([a, c], reps=50)
    assert f.ratio[0.01] == pytest.approx((2.0, 2.0, 2.0))
    assert f.one[0.01][0][1] < f.one[0.01][0][2]  # although each side's own cost has one


def test_repeats_are_pooled_and_do_not_halve_the_cost() -> None:
    one = breakeven.fit([run("A", 0.01, 1200, 1.0)], reps=5).one[0.01][0][0]
    two = breakeven.fit([run("A", 0.01, 1200, 1.0)] * 2, reps=5)
    assert two.one[0.01][0][0] == pytest.approx(one) == pytest.approx(1000 / 600)
    assert two.levels[0].rate == pytest.approx(1200 / 3600)


def test_one_level_is_not_a_curve() -> None:
    f = breakeven.fit(
        [run("A", 0.04, 4800, 1.0), run("C", 0.04, 4800, 2.0), run("C", 0.01, 1200, 2.0)], reps=5
    )
    assert f.crossing is None
    assert "Still to run: A at p 0.01" in breakeven.verdict(f)


def test_one_machine_cheaper_throughout_is_said_plainly() -> None:
    rows = [
        run(c, p, n, u) for p, n in ((0.01, 1200), (0.04, 4800)) for c, u in (("A", 1), ("C", 2))
    ]
    text = breakeven.table(rows)
    assert "none between 0.33 and 1.33 requests a second" in text
    assert "cheaper per correct answer at every level both have run" in text


def test_other_hours_are_left_out_and_unpaired_arrivals_refused() -> None:
    quiet = run("A", 0.01, 60, 1.0, window="quiet")
    assert [x.rate for x in breakeven.levels([quiet, run("C", 0.01, 1200, 1.0)])] == [1200 / 3600]
    with pytest.raises(ValueError, match="same arrivals"):
        breakeven.levels([run("A", 0.01, 1200, 1.0), run("C", 0.01, 1201, 1.0)])


def test_the_readme_table_is_what_the_report_makes() -> None:
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    body = breakeven.table(headline.read_all(root / "results" / "replays"))
    assert report.fill(readme, "breakeven", body) == readme
