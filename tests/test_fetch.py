"""The weight arms end with the manifest's files present at their sizes, or fail."""

from __future__ import annotations

import json
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from ballast.coldstart import fetch

FILES = {"config.json": b"{}", "model.safetensors": b"x" * 4096}
MANIFEST = {"files": {k: len(v) for k, v in FILES.items()}}


def _lay(dest: Path, files: dict[str, bytes]) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for k, v in files.items():
        (dest / k).write_bytes(v)
    (dest / "manifest.json").write_text(json.dumps(MANIFEST))


def test_disk_accepts_the_files_at_their_sizes(tmp_path: Path) -> None:
    _lay(tmp_path, FILES)
    got = fetch.disk(tmp_path, timeout_s=1)
    assert (got.files, got.bytes) == (2, 4098)


def test_disk_reads_every_byte_in_parallel_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _lay(tmp_path, FILES)
    reads: list[tuple[int, int]] = []
    real = fetch._read_range

    def spy(path: Path, offset: int, n: int) -> int:
        reads.append((offset, n))
        return real(path, offset, n)

    monkeypatch.setattr(fetch, "_read_range", spy)
    monkeypatch.setattr(fetch, "READ_CHUNK", 1000)
    got = fetch.disk(tmp_path, timeout_s=1)
    assert got.bytes == 4098
    # model.safetensors in five chunks (the last one short), config.json in one.
    assert sorted(reads) == [
        (0, 2),
        (0, 1000),
        (1000, 1000),
        (2000, 1000),
        (3000, 1000),
        (4000, 96),
    ]


def test_disk_refuses_a_short_file(tmp_path: Path) -> None:
    _lay(tmp_path, {**FILES, "model.safetensors": b"x" * 10})
    with pytest.raises(fetch.WeightsMissing, match="manifest says 4096"):
        fetch.disk(tmp_path, timeout_s=1)


def test_disk_waits_for_the_mount_then_gives_up(tmp_path: Path) -> None:
    with pytest.raises(fetch.WeightsMissing, match="did not appear"):
        fetch.disk(tmp_path, timeout_s=0.2, poll_s=0.05)


@mock_aws
def test_s3_downloads_the_manifest_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="weights-bucket")
    for k, v in FILES.items():
        s3.put_object(Bucket="weights-bucket", Key=f"repo/rev/{k}", Body=v)
    s3.put_object(
        Bucket="weights-bucket", Key="repo/rev/manifest.json", Body=json.dumps(MANIFEST).encode()
    )
    got = fetch.s3("s3://weights-bucket/repo/rev", tmp_path / "weights")
    assert (got.files, got.bytes) == (2, 4098)
    assert (tmp_path / "weights" / "model.safetensors").read_bytes() == FILES["model.safetensors"]
