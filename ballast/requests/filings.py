"""06's 705 post-cutoff test filings, read from its public dataset at a pinned revision.

The dataset repository publishes `items.jsonl` (every split, one `SplitItem` per line) and a
`SHA256SUMS`. The loader fetches the file at the revision pinned here, refuses it unless its
checksum matches, keeps the post-cutoff test split and refuses that unless it holds exactly
705 filings, the number every 06 accuracy figure is over.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
from smallprint.data.build import SplitItem
from smallprint.data.split import Split

DATASET = "Peter-A-P/smallprint-sec-extraction"
#: The dataset revision of 2026-11-07, and the checksum its SHA256SUMS gives for items.jsonl.
REVISION = "6425850007fbeffa4ca8a3a8ea936a795c6b42f3"
ITEMS_SHA256 = "13dc546b3d616ac9098c21a37ab784c9a285fb96bd5aa8e84ec0e461a13a0ed3"
TEST_SPLIT = Split.TEST_POST_CUTOFF
TEST_SIZE = 705


def items_url(revision: str = REVISION) -> str:
    return f"https://huggingface.co/datasets/{DATASET}/resolve/{revision}/items.jsonl"


def fetch_items(dest_dir: Path, *, client: httpx.Client | None = None) -> Path:
    """Download items.jsonl at the pinned revision, verified. Idempotent."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"smallprint-items-{REVISION[:12]}.jsonl"
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == ITEMS_SHA256:
        return path
    own = client is None
    http = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(120.0))
    try:
        response = http.get(items_url())
        response.raise_for_status()
        body = response.content
    finally:
        if own:
            http.close()
    got = hashlib.sha256(body).hexdigest()
    if got != ITEMS_SHA256:
        raise ValueError(f"items.jsonl at {REVISION[:12]} hashes to {got}, pinned {ITEMS_SHA256}")
    path.write_bytes(body)
    return path


def test_filings(path: Path) -> list[SplitItem]:
    """The post-cutoff test split, in file order, checked for its size."""
    items = [
        item
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
        for item in [SplitItem.model_validate_json(line)]
        if item.split is TEST_SPLIT
    ]
    if len(items) != TEST_SIZE:
        raise ValueError(f"expected {TEST_SIZE} post-cutoff test filings, found {len(items)}")
    return items
