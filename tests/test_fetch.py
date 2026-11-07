"""The trace loader parses both years' formats, sorts, and refuses a changed file."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import numpy as np
import pytest

from ballast.trace.fetch import ChecksumMismatch, TraceSource, fetch, parse

CSV_2024 = (
    "TIMESTAMP,ContextTokens,GeneratedTokens\n"
    "2024-05-10 00:00:00.009930+00:00,2162,5\n"
    "2024-05-10 00:00:01.500000+00:00,10,1\n"
    "2024-05-10 00:00:00.017335+00:00,2399,6\n"
)
CSV_2023 = (
    "TIMESTAMP,ContextTokens,GeneratedTokens\n"
    "2023-11-16 18:17:03.9799600,4808,10\n"
    "2023-11-16 18:17:04.0319600,3180,8"
)


def test_parses_2024_and_sorts(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    path.write_text(CSV_2024)
    a = parse(path, "t")
    assert len(a) == 3
    assert a.reordered == 2
    assert np.all(np.diff(a.t_us) >= 0)
    assert int(a.t_us[0]) == 1_715_299_200_009_930
    assert a.context_tokens.tolist() == [2162, 2399, 10]
    # The cache is used the second time and gives the same arrays.
    b = parse(path, "t")
    assert np.array_equal(a.t_us, b.t_us)


def test_parses_2023_seven_digit_fractions(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    path.write_text(CSV_2023)
    a = parse(path, "t")
    assert (int(a.t_us[1]) - int(a.t_us[0])) == 52_000


def test_refuses_non_utc(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    path.write_text("TIMESTAMP,ContextTokens,GeneratedTokens\n2024-05-10 00:00:00.1+02:00,1,1\n")
    with pytest.raises(ValueError, match="UTC"):
        parse(path, "t")


def _source(body: bytes, sha: str | None = None) -> TraceSource:
    return TraceSource(
        key="fixture",
        url="https://example.invalid/t.csv",
        sha256=sha or hashlib.sha256(body).hexdigest(),
        size=len(body),
        rows=3,
        licence="CC BY 4.0",
        citation="fixture",
    )


def test_fetch_verifies_and_writes_manifest(tmp_path: Path) -> None:
    body = CSV_2024.encode()
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))
    )
    path = fetch(_source(body), tmp_path, client=client)
    assert path.read_bytes() == body
    assert (tmp_path / "fixture.csv.manifest.json").exists()


def test_fetch_refuses_a_changed_file(tmp_path: Path) -> None:
    body = CSV_2024.encode()
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))
    )
    with pytest.raises(ChecksumMismatch):
        fetch(_source(body, sha="0" * 64), tmp_path, client=client)
    assert not (tmp_path / "fixture.csv").exists()
