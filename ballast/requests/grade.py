"""A replay's answers, graded by 06's grader (PLAN.md 2.4), imported rather than copied.

One outcome per request, in the order the replay sent them. A request that failed, timed out
or never finished is an answer that was not correct (CLAUDE.md): every field wrong, not
dropped and not set aside as ungradeable, which is where this differs from 06's own
`grade_run`, written for a benchmark that retried nothing and lost almost nothing.

An answer is **correct** when every field is right (06's exact match, "the number a user of
the extractor actually feels"); the fifteen fields are kept as a bit mask, in the schema's
order, for the gate's one suite per field.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence

from pydantic import BaseModel, ConfigDict
from smallprint.data.build import SplitItem
from smallprint.grade import grade_item
from smallprint.schema import FIELDS

from ballast.replay.client import RequestRecord

#: The schema's fields in its own order; bit i of `Outcome.fields` is FIELD_NAMES[i].
FIELD_NAMES: tuple[str, ...] = tuple(FIELDS)


class Outcome(BaseModel):
    model_config = ConfigDict(frozen=True)

    request_id: str
    filing_id: str
    #: When the request was due to leave, seconds into the window.
    scheduled_s: float
    #: Send to last token, seconds; None for a request that never finished.
    latency_s: float | None
    ttft_s: float | None
    ok: bool
    #: Every field right.
    correct: bool
    #: Bit i set when FIELD_NAMES[i] was right.
    fields: int
    #: The answer's text, hashed (sha256, 16 hex digits): byte identity without the text.
    answer_sha: str | None = None

    def field(self, name: str) -> bool:
        return bool(self.fields >> FIELD_NAMES.index(name) & 1)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def grade(records: Iterable[RequestRecord], items: Sequence[SplitItem]) -> list[Outcome]:
    """Grade each record against its filing. A filing outside `items` is refused."""
    by_id: Mapping[str, SplitItem] = {s.item.item_id: s for s in items}
    out = []
    for r in records:
        split = by_id.get(r.filing_id)
        if split is None:
            raise ValueError(
                f"{r.request_id} asked about {r.filing_id}, which is not a test filing"
            )
        answered = r.ok and r.answer is not None
        mask = 0
        if answered:
            item = split.item
            g = grade_item(item.item_id, r.answer, item.truth, item.context)
            right = {o.field for o in g.outcomes if o.correct}
            mask = sum(1 << i for i, name in enumerate(FIELD_NAMES) if name in right)
        out.append(
            Outcome(
                request_id=r.request_id,
                filing_id=r.filing_id,
                scheduled_s=r.scheduled_s,
                latency_s=r.done_s - r.sent_s if answered else None,
                ttft_s=r.first_token_s - r.sent_s
                if answered and r.first_token_s is not None
                else None,
                ok=answered,
                correct=mask == (1 << len(FIELD_NAMES)) - 1,
                fields=mask,
                answer_sha=digest(r.answer) if answered and r.answer is not None else None,
            )
        )
    return out
