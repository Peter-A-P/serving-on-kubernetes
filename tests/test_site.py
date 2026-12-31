"""The results site says what the README says: every number on it is a cell of a README table or
is computed from the same records, and the build refuses a page and a table that disagree."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ballast import headline, site

REPO = Path(__file__).resolve().parent.parent
README = (REPO / "README.md").read_text(encoding="utf-8")


def test_a_token_nothing_supplies_is_refused() -> None:
    assert site.fill("{{a}} b", {"a": "1"}, "p") == ("1 b", {"a"})
    with pytest.raises(site.SiteError, match="missing"):
        site.fill("{{missing}}", {"a": "1"}, "p")


def test_every_value_is_used_and_every_token_filled() -> None:
    asked = {
        t for p in (REPO / "site").glob("*.html") for t in site.TOKEN.findall(p.read_text("utf-8"))
    }
    assert asked == set(site.values(REPO)) | {"version", "built", "architecture_sections"}


def test_an_estimate_is_read_as_the_table_writes_it() -> None:
    assert site.estimate("0.14 [0.13, 0.15]") == {"v": 0.14, "lo": 0.13, "hi": 0.15}
    assert site.estimate("1 [0, 4]%") == {"v": 1.0, "lo": 0.0, "hi": 4.0}
    assert site.estimate("89% [87, 90]") == {"v": 89.0, "lo": 87.0, "hi": 90.0}
    assert site.estimate("1,194 [1,169, 1,218]") == {"v": 1194.0, "lo": 1169.0, "hi": 1218.0}
    assert site.estimate("inf [9.8, inf]") == {"v": None, "lo": 9.8, "hi": None}
    with pytest.raises(site.SiteError):
        site.estimate("too few calls")


def test_a_table_the_report_has_not_filled_is_refused() -> None:
    with pytest.raises(site.SiteError, match="no headline table"):
        site.rows("nothing here", "headline")
    empty = "<!-- report:headline -->\nsoon\n<!-- /report:headline -->"
    with pytest.raises(site.SiteError, match="empty"):
        site.rows(empty, "headline")


def test_the_picker_agrees_with_the_headline_table_at_the_target() -> None:
    """The one share the page computes for itself is the table's own cell, interval included."""
    table = site._headline(README)
    picker = site.data(REPO)["picker"]
    at = site.WAITS.index(headline.TARGET_S)
    for (window, p), level in zip(site.LEVELS, picker, strict=True):
        for setup in level["setups"]:
            cell = site.estimate(table[setup["key"], window, p]["Inside target"])
            shown = [round(100 * x) for x in setup["within"][at]]
            assert shown == pytest.approx([cell["v"], cell["lo"], cell["hi"]], abs=1)


def test_the_picker_names_the_cheapest_setup_that_is_fast_enough() -> None:
    for level in site.data(REPO)["picker"]:
        cost = {s["key"]: s["cost"]["v"] for s in level["setups"]}
        for i, named in enumerate(level["cheapest"]):
            fast = [s["key"] for s in level["setups"] if s["within"][i][0] >= site.ENOUGH]
            assert named == (min(fast, key=cost.__getitem__) if fast else None)


def test_the_charts_carry_no_filing_and_no_answer() -> None:
    text = json.dumps(site.data(REPO), allow_nan=False)
    assert not re.search(r"\d{10}-\d{2}-\d{6}", text)


def test_the_architecture_page_shows_every_diagram() -> None:
    page = site.architecture(REPO / "docs")
    for svg in (REPO / "docs" / "architecture").glob("*.svg"):
        assert f'src="architecture/{svg.name}"' in page


def test_nothing_on_the_page_is_inline_or_from_another_host() -> None:
    """The content security policy allows neither, so either would fail only in production."""
    for page in (REPO / "site").glob("*.html"):
        text = page.read_text(encoding="utf-8")
        assert not re.search(r"<script(?![^>]*src=)|<style|\sstyle=|\son[a-z]+=", text)
        assert not re.search(r'(?:src|rel="stylesheet" href)="https?:', text)
