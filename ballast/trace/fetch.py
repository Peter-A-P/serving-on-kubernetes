"""The Azure LLM inference traces: fetched, checked against a pinned checksum, parsed once.

Nothing raw is committed. The loader fetches a file, refuses it unless its SHA-256 is the one
pinned here, and writes a manifest beside it. Parsing turns the TIMESTAMP column into integer
microseconds since the Unix epoch (UTC), so that the mapping from arrival to filing is a
function of an integer and cannot drift with floating-point formatting.

The trace supplies arrival times only (CLAUDE.md). The token columns are parsed because they
are in the file and cost nothing to keep, and because docs/data.md reports their
distribution beside the filings' to say plainly how far apart the two are; nothing chooses a
filing by them.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import numpy as np
from numpy.typing import NDArray

_CC_BY = "CC BY 4.0 (https://github.com/Azure/AzurePublicDataset/blob/master/LICENSE)"
_SPLITWISE = (
    "Patel, Choukse, Zhang, Shah, Goiri, Maleki, Bianchini. Splitwise: Efficient generative "
    "LLM inference using phase splitting. ISCA 2024."
)
_DYNAMO = (
    "Stojkovic, Zhang, Goiri, Torrellas, Choukse. DynamoLLM: Designing LLM Inference Clusters "
    "for Performance and Energy Efficiency. HPCA 2025."
)
_RAW = "https://raw.githubusercontent.com/Azure/AzurePublicDataset/master/data"
_REL = "https://github.com/Azure/AzurePublicDataset/releases/download/dataset-llm-2024"


@dataclass(frozen=True)
class TraceSource:
    """One published trace file and what is known about it before it is fetched."""

    key: str
    url: str
    sha256: str
    size: int
    rows: int
    licence: str
    citation: str


#: Checksums and sizes read from the files fetched on 2026-11-07. A file that has changed
#: upstream is refused rather than silently replayed: the sealed windows name a checksum.
SOURCES: dict[str, TraceSource] = {
    s.key: s
    for s in (
        TraceSource(
            key="azure2023-code",
            url=f"{_RAW}/AzureLLMInferenceTrace_code.csv",
            sha256="54e9a6d2a4bd06ba1e060304b900abbc74cbea53de96506e60fe5bb4f2277fb6",
            size=320_117,
            rows=8_819,
            licence=_CC_BY,
            citation=_SPLITWISE,
        ),
        TraceSource(
            key="azure2023-conv",
            url=f"{_RAW}/AzureLLMInferenceTrace_conv.csv",
            sha256="2f1e5b666d4e3055fdbba98598ce2ec307767b9064e03e2fa46676dbcc7d0bf8",
            size=719_188,
            rows=19_366,
            licence=_CC_BY,
            citation=_SPLITWISE,
        ),
        TraceSource(
            key="azure2024-code",
            url=f"{_REL}/AzureLLMInferenceTrace_code_1week.csv",
            sha256="71de5c55cbc35f8f1ed0b6b7806b4cd1e9764b0058469725a6aac98023a1448f",
            size=691_989_454,
            rows=16_803_695,
            licence=_CC_BY,
            citation=_DYNAMO,
        ),
        TraceSource(
            key="azure2024-conv",
            url=f"{_REL}/AzureLLMInferenceTrace_conv_1week.csv",
            sha256="a0cc9b969a9bbf0fd811802cbf4323edd3a209ace791e3799ad4f9207f213941",
            size=1_135_195_393,
            rows=27_303_999,
            licence=_CC_BY,
            citation=_DYNAMO,
        ),
    )
}

#: The trace the measured replays use (PLAN.md 2.3): the 2024 code service, whose quietest
#: hour is 33 times below its busiest; the conversation service's is under 4 times.
HEADLINE = "azure2024-code"


class ChecksumMismatch(ValueError):
    """A fetched file is not the file the checksums were pinned from."""


def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def _manifest_path(path: Path) -> Path:
    return path.with_suffix(path.suffix + ".manifest.json")


def fetch(source: TraceSource, dest_dir: Path, *, client: httpx.Client | None = None) -> Path:
    """Download `source` into `dest_dir`, verify it and write its manifest. Idempotent."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"{source.key}.csv"
    if path.exists() and sha256_of(path) == source.sha256:
        return path
    partial = path.with_suffix(".csv.partial")
    own = client is None
    http = client or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60.0))
    try:
        with http.stream("GET", source.url) as response:
            response.raise_for_status()
            with partial.open("wb") as fh:
                for block in response.iter_bytes(1 << 20):
                    fh.write(block)
    finally:
        if own:
            http.close()
    got = sha256_of(partial)
    if got != source.sha256:
        partial.unlink()
        raise ChecksumMismatch(
            f"{source.key}: fetched {got}, pinned {source.sha256}; the upstream file has "
            "changed, and the sealed windows were chosen from the pinned one"
        )
    partial.replace(path)
    _manifest_path(path).write_text(
        json.dumps(
            {
                "key": source.key,
                "url": source.url,
                "sha256": source.sha256,
                "bytes": path.stat().st_size,
                "licence": source.licence,
                "citation": source.citation,
                "fetched_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            },
            indent=2,
        )
        + "\n"
    )
    return path


@dataclass(frozen=True)
class Arrivals:
    """A parsed trace: one entry per request, sorted by arrival time."""

    source: str
    #: Arrival time, integer microseconds since the Unix epoch, UTC.
    t_us: NDArray[np.int64]
    context_tokens: NDArray[np.int32]
    generated_tokens: NDArray[np.int32]
    #: Rows that were out of order in the file and were sorted into place.
    reordered: int

    def __len__(self) -> int:
        return int(self.t_us.shape[0])

    def seconds(self, origin_us: int) -> NDArray[np.float64]:
        """Arrival times in seconds after `origin_us`."""
        return (self.t_us - origin_us).astype(np.float64) / 1e6

    def between(self, start_us: int, end_us: int) -> Arrivals:
        """The arrivals in [start_us, end_us)."""
        lo, hi = np.searchsorted(self.t_us, [start_us, end_us], side="left")
        return Arrivals(
            source=self.source,
            t_us=self.t_us[lo:hi],
            context_tokens=self.context_tokens[lo:hi],
            generated_tokens=self.generated_tokens[lo:hi],
            reordered=0,
        )


def _normalise_timestamp(raw: str) -> str:
    """'2024-05-10 00:00:00.009930+00:00' or '2023-11-16 18:17:03.9799600' to an ISO string
    numpy parses at microsecond precision. The 2023 files carry seven fractional digits; the
    seventh (100 ns) is truncated, which no interval in this project can see."""
    text = raw.strip()
    if text.endswith("+00:00"):
        text = text[:-6]
    elif text.endswith("Z"):
        text = text[:-1]
    if "+" in text[10:] or "-" in text[10:]:
        raise ValueError(f"timestamp {raw!r} is not UTC; the loader only accepts UTC")
    date, _, frac = text.partition(".")
    return date.replace(" ", "T") + ("." + frac[:6] if frac else "")


def _rows(path: Path) -> Iterator[tuple[str, int, int]]:
    with path.open(encoding="utf-8") as fh:
        header = fh.readline().strip().lstrip("﻿")
        if header.split(",") != ["TIMESTAMP", "ContextTokens", "GeneratedTokens"]:
            raise ValueError(f"{path}: unexpected header {header!r}")
        for line in fh:
            if not line.strip():
                continue
            ts, ctx, gen = line.rstrip("\n").split(",")
            yield _normalise_timestamp(ts), int(ctx), int(gen)


def parse(path: Path, source: str) -> Arrivals:
    """Parse a trace CSV. Caches the arrays beside it as .npz, keyed by the file's checksum."""
    digest = sha256_of(path)
    cache = path.with_suffix(".npz")
    if cache.exists():
        with np.load(cache) as z:
            if str(z["sha256"]) == digest:
                return Arrivals(
                    source=source,
                    t_us=z["t_us"],
                    context_tokens=z["context_tokens"],
                    generated_tokens=z["generated_tokens"],
                    reordered=int(z["reordered"]),
                )
    # Parsed in chunks: a week of the conversation trace is 27 million rows, and a Python
    # list of that many timestamp strings does not fit comfortably in a laptop's memory.
    t_parts: list[NDArray[np.int64]] = []
    c_parts: list[NDArray[np.int32]] = []
    g_parts: list[NDArray[np.int32]] = []
    stamps: list[str] = []
    ctx: list[int] = []
    gen: list[int] = []

    def flush() -> None:
        t_parts.append(np.array(stamps, dtype="datetime64[us]").astype(np.int64))
        c_parts.append(np.array(ctx, dtype=np.int32))
        g_parts.append(np.array(gen, dtype=np.int32))
        stamps.clear()
        ctx.clear()
        gen.clear()

    for ts, c, g in _rows(path):
        stamps.append(ts)
        ctx.append(c)
        gen.append(g)
        if len(stamps) >= 1_000_000:
            flush()
    flush()
    arrivals = from_arrays(
        source, np.concatenate(t_parts), np.concatenate(c_parts), np.concatenate(g_parts)
    )
    np.savez(
        cache,
        sha256=np.array(digest),
        t_us=arrivals.t_us,
        context_tokens=arrivals.context_tokens,
        generated_tokens=arrivals.generated_tokens,
        reordered=np.array(arrivals.reordered),
    )
    return arrivals


def from_arrays(
    source: str,
    t_us: NDArray[np.int64],
    context_tokens: NDArray[np.int32] | None = None,
    generated_tokens: NDArray[np.int32] | None = None,
) -> Arrivals:
    """Build `Arrivals` from arrays, sorting stably and counting what had to move."""
    n = t_us.shape[0]
    ctx = context_tokens if context_tokens is not None else np.zeros(n, dtype=np.int32)
    gen = generated_tokens if generated_tokens is not None else np.zeros(n, dtype=np.int32)
    order = np.argsort(t_us, kind="stable")
    reordered = int(np.count_nonzero(order != np.arange(n)))
    return Arrivals(
        source=source,
        t_us=np.ascontiguousarray(t_us[order], dtype=np.int64),
        context_tokens=np.ascontiguousarray(ctx[order], dtype=np.int32),
        generated_tokens=np.ascontiguousarray(gen[order], dtype=np.int32),
        reordered=reordered,
    )


def load(key: str, data_dir: Path) -> Arrivals:
    """Fetch (if needed), verify and parse the trace named `key`."""
    source = SOURCES[key]
    return parse(fetch(source, data_dir), key)
