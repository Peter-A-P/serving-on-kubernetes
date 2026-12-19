"""06's grader on a replay's records: a failed request is an answer that was not correct."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from smallprint.data.build import SplitItem

from ballast.replay.client import RequestRecord
from ballast.requests import grade

SAMPLE = Path(__file__).parent / "fixtures" / "items-sample.jsonl"
ITEMS = [
    SplitItem.model_validate_json(line) for line in SAMPLE.read_text("utf-8").splitlines() if line
]
ITEM = ITEMS[0].item


def record(answer: str | None, *, ok: bool = True, filing: str = ITEM.item_id) -> RequestRecord:
    return RequestRecord(
        request_id="r1",
        filing_id=filing,
        scheduled_s=10.0,
        sent_s=10.01,
        first_token_s=10.51 if ok else None,
        done_s=15.01,
        status="ok" if ok else "timeout",
        ok=ok,
        retries=0,
        answer=answer,
        input_tokens=0,
        output_tokens=0,
        replica=None,
        in_flight_at_send=1,
        ledger_call_uid=None,
    )


def truth() -> dict[str, object]:
    out: dict[str, object] = json.loads(ITEM.truth.model_dump_json())
    return out


def test_the_true_answer_is_correct_in_every_field() -> None:
    [o] = grade.grade([record(json.dumps(truth()))], ITEMS)
    assert o.correct and o.ok
    assert all(o.field(f) for f in grade.FIELD_NAMES)
    assert o.latency_s == pytest.approx(5.0)
    assert o.ttft_s == pytest.approx(0.5)


def test_one_wrong_field_is_not_a_correct_answer() -> None:
    answer = truth()
    answer["fiscal_period"] = "Q2" if answer["fiscal_period"] != "Q2" else "Q3"
    [o] = grade.grade([record(json.dumps(answer))], ITEMS)
    assert not o.correct
    assert not o.field("fiscal_period")
    assert sum(o.field(f) for f in grade.FIELD_NAMES) == len(grade.FIELD_NAMES) - 1


def test_a_failed_request_counts_as_wrong_not_dropped() -> None:
    [o] = grade.grade([record(None, ok=False)], ITEMS)
    assert not o.ok and not o.correct and o.fields == 0 and o.latency_s is None


def test_unparseable_text_is_wrong_in_every_field() -> None:
    [o] = grade.grade([record("I cannot help with that.")], ITEMS)
    assert o.ok and not o.correct and o.fields == 0


def test_a_filing_outside_the_test_set_is_refused() -> None:
    with pytest.raises(ValueError, match="not a test filing"):
        grade.grade([record("{}", filing="nope")], ITEMS)
