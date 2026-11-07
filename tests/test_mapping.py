"""The arrival-to-filing mapping is deterministic and stays inside the test set."""

from __future__ import annotations

from collections import Counter

import pytest

from ballast.trace.mapping import FilingSet

IDS = [f"filing-{i:04d}" for i in range(705)]
TIMES = [1_715_299_200_000_000 + 37_123 * k for k in range(20_000)]


def test_same_window_same_filings_same_order() -> None:
    a = FilingSet(IDS).map("azure2024-code", TIMES)
    b = FilingSet(list(reversed(IDS))).map("azure2024-code", TIMES)
    assert a == b


def test_never_draws_outside_the_set() -> None:
    fs = FilingSet(IDS)
    assert set(fs.map("azure2024-code", TIMES)) <= set(IDS)


def test_depends_on_trace_and_time() -> None:
    fs = FilingSet(IDS)
    assert fs.map("azure2024-code", TIMES[:200]) != fs.map("azure2024-conv", TIMES[:200])
    assert fs.filing_for("x", TIMES[0]) == fs.filing_for("x", TIMES[0])


def test_spreads_over_the_set() -> None:
    counts = Counter(FilingSet(IDS).map("azure2024-code", TIMES))
    assert len(counts) > 690
    # 20,000 draws over 705 filings is about 28 each; no filing should dominate.
    assert max(counts.values()) < 60


def test_refuses_empty_or_duplicate_sets() -> None:
    with pytest.raises(ValueError):
        FilingSet([])
    with pytest.raises(ValueError):
        FilingSet(["a", "a"])
