"""Arrival to filing: a keyed hash of the arrival's timestamp picks one of 06's test filings.

The trace says when a request arrives; 06's 705 post-cutoff test filings say what it asks,
because a graded input is what makes "per correct answer" possible (PLAN.md 2.3). The
choice is HMAC-SHA256 over the trace's name and the arrival's integer microsecond
timestamp, reduced modulo the number of filings in their sorted order. So:

- the same replay sends the same filings in the same order, on any machine;
- the filing does not depend on the thinning draw, so a thinner replay of the same window
  sends a subset of the same requests, which is what lets the break-even curve pair them;
- nothing outside the given set can be drawn.

The key is public and committed. It is not a secret; it exists so that the mapping is a
named, versioned function rather than whatever Python's `hash` does this year.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Sequence

MAPPING_KEY = b"ballast/mapping/v1"


class FilingSet:
    """A fixed, sorted set of filing ids that arrivals are mapped onto."""

    def __init__(self, ids: Sequence[str]) -> None:
        if not ids:
            raise ValueError("cannot map arrivals onto an empty set of filings")
        unique = sorted(set(ids))
        if len(unique) != len(ids):
            raise ValueError("filing ids must be unique")
        self.ids: tuple[str, ...] = tuple(unique)

    def __len__(self) -> int:
        return len(self.ids)

    def __contains__(self, item: object) -> bool:
        return item in self.ids

    def filing_for(self, source: str, t_us: int) -> str:
        message = f"{source}:{int(t_us)}".encode()
        digest = hmac.new(MAPPING_KEY, message, hashlib.sha256).digest()
        return self.ids[int.from_bytes(digest[:8], "big") % len(self.ids)]

    def map(self, source: str, t_us: Sequence[int]) -> list[str]:
        return [self.filing_for(source, t) for t in t_us]
