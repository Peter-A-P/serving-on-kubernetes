"""The engine table: which filings each run answers, the prompt check that stands between a
wrong template and an hour of paid time, and the arithmetic."""

from __future__ import annotations

import itertools
import json
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from boundary import ChatResponse, Usage

from ballast import engines
from ballast.requests.filings import TEST_SIZE


def test_the_levels_share_no_filing_with_the_run_before() -> None:
    items = list(range(TEST_SIZE))
    small = [engines.filings_for(items, c) for c, part in engines.LEVELS if part is not None]
    for before, after in itertools.pairwise(small):
        assert not set(before) & set(after)
    parts = {part: engines.filings_for(items, c) for c, part in engines.LEVELS if part is not None}
    assert sorted(x for p in parts.values() for x in p) == items, "the thirds cover every filing"
    assert engines.filings_for(items, 64) == items
    with pytest.raises(ValueError, match="not a level"):
        engines.filings_for(items, 32)


def _response(read: int, cached: int = 0, text: str = "{}", status: int = 200) -> ChatResponse:
    usage = Usage(input_tokens=read - cached, output_tokens=5, cache_read_tokens=cached)
    return cast(ChatResponse, SimpleNamespace(ok=True, text=text, status=status, usage=usage))


def test_a_second_start_token_stops_the_run() -> None:
    engines.check_prompt(_response(engines.PROMPT_TOKENS))
    engines.check_prompt(_response(engines.PROMPT_TOKENS, cached=3000))
    with pytest.raises(engines.PromptDiffers, match="3454 prompt tokens"):
        engines.check_prompt(_response(engines.PROMPT_TOKENS + 1))
    with pytest.raises(engines.PromptDiffers, match="no answer"):
        engines.check_prompt(_response(engines.PROMPT_TOKENS, text=""))


def _run(
    engine: str, lat: Sequence[float | None], span: float, c: int = 2, **o: Any
) -> dict[str, Any]:
    return {
        "run_id": f"{engine}-{c}",
        "engine": engine,
        "concurrency": c,
        "started_at_utc": "2026-12-30T00:00:00",
        "span_s": span,
        "usd_per_hour": 3.6,
        "prices_read_on": "2026-12-30",
        "rows": [[f"f{i}", x, int(x is not None), 0, "a"] for i, x in enumerate(lat)],
        **o,
    }


def test_rate_share_and_price() -> None:
    # 100 requests of 4 s and 100 of 6 s, two at a time: 500 s, 0.4 a second, half inside.
    r = _run("vllm", [4.0] * 100 + [6.0] * 100, 500)
    s = engines.stats(r, 3.6)
    assert s["rate"][0] == pytest.approx(0.4)
    assert s["good"][0] == pytest.approx(0.2)
    assert s["usd"][0] == pytest.approx(2.5)  # US$0.001 a second, 0.4 correct a second
    for point, lo, hi in s.values():
        assert lo <= point <= hi


def test_a_uniformly_faster_engine_has_a_tight_ratio() -> None:
    lat = [3.0 + i / 100 for i in range(200)]
    base = _run("vllm", list(lat), sum(lat) / 2)
    fast = _run("trtllm", [x / 2 for x in lat], sum(lat) / 4)
    got = engines.against(fast, base)
    assert got == pytest.approx((2.0, 2.0, 2.0))


def test_a_failed_request_never_reads_as_fast() -> None:
    base = _run("vllm", [4.0] * 50, 100)
    lost = _run("triton", [4.0] * 49 + [None], 100)
    assert engines.against(lost, base) is None
    row = next(x for x in engines.table([base, lost]).splitlines() if x.startswith("| Triton"))
    assert "requests failed" in row and "98% [" in row


def test_different_filings_cannot_be_paired() -> None:
    base, other = _run("vllm", [4.0] * 5, 10), _run("triton", [4.0] * 6, 10)
    with pytest.raises(ValueError, match="different filings"):
        engines.against(other, base)


def test_the_table_needs_vllm_one_price_and_one_run_of_each() -> None:
    a = _run("vllm", [4.0] * 5, 10)
    with pytest.raises(ValueError, match="no vLLM run"):
        engines.table([_run("triton", [4.0] * 5, 10)])
    with pytest.raises(ValueError, match="twice"):
        engines.table([a, a])
    with pytest.raises(ValueError, match="more than one price file"):
        engines.table([a, _run("triton", [4.0] * 5, 10, usd_per_hour=1.0)])


def test_only_measured_engine_runs_are_extracted(tmp_path: Path) -> None:
    prices: Any = None
    for header, why in (
        ({"kind": "closed"}, "not an engine run"),
        ({"kind": "engine", "environment": "development"}, "only measured"),
    ):
        (tmp_path / "run.json").write_text(json.dumps(header), encoding="utf-8")
        with pytest.raises(ValueError, match=why):
            engines.extract(tmp_path, prices, [])
