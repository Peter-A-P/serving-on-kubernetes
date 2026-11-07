"""06's filings: the loader keeps only the post-cutoff test split and refuses a wrong count.

The fixture is three rows of 06's public dataset (two post-cutoff test filings and one
training filing), SEC public records, copied verbatim from the pinned revision.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ballast.requests import filings

SAMPLE = Path(__file__).parent / "fixtures" / "items-sample.jsonl"


def test_keeps_only_the_post_cutoff_split(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(filings, "TEST_SIZE", 2)
    items = filings.test_filings(SAMPLE)
    assert [i.split for i in items] == [filings.TEST_SPLIT, filings.TEST_SPLIT]


def test_refuses_a_split_of_the_wrong_size() -> None:
    with pytest.raises(ValueError, match="705"):
        filings.test_filings(SAMPLE)


def test_refuses_a_file_that_is_not_the_pinned_one(tmp_path: Path) -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"{}\n"))
    )
    with pytest.raises(ValueError, match="pinned"):
        filings.fetch_items(tmp_path, client=client)
    assert not list(tmp_path.iterdir())
