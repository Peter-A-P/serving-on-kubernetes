"""Put the weights in a directory before vLLM starts: the cold-start arms (PLAN.md 2.8).

Each arm runs this as the server pod's init container and differs only in where the bytes come
from. vLLM then loads the directory, so the four arms load the same files the same way.

- **hub**: the Hugging Face hub at the pinned revision, with `snapshot_download`, the call
  vLLM itself makes when given a repository name (parallel Xet transfer included).
- **s3**: the kept weight bucket in the same region (`deploy/terraform/kept`), filled by the
  bake (`deploy/eks/bake.sh`), with boto3's parallel ranged downloads.
- **disk**: an EBS volume already on the node, restored from a snapshot or part of a baked
  machine image, mounted by the node's user data. Nothing is copied: the manifest's files must
  be there at their sizes, and every byte is read once, in parallel, before vLLM starts. A
  restored volume fetches each block from S3 the first time it is read; vLLM reads the file
  one piece at a time, which ran at about 9 MB/s (the first session, docs/coldstart.md). The
  read puts that cost here, in the weights, and leaves the file in the page cache, as a
  download into the pod leaves the hub's and s3's.

Every arm ends with the manifest's files present at their sizes, or fails.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

Source = Literal["hub", "s3", "disk"]
MANIFEST = "manifest.json"


class WeightsMissing(RuntimeError):
    """The weights did not arrive, or arrived at the wrong sizes."""


@dataclass(frozen=True)
class Fetched:
    source: str
    files: int
    bytes: int
    seconds: float

    def line(self) -> str:
        rate = self.bytes / self.seconds / 1e6 if self.seconds > 0 else 0.0
        return json.dumps(
            {
                "event": "weights_present",
                "source": self.source,
                "files": self.files,
                "bytes": self.bytes,
                "seconds": round(self.seconds, 3),
                "mb_per_s": round(rate, 1),
            }
        )


def check(dest: Path, sizes: dict[str, int]) -> int:
    """The manifest's files are in `dest` at their sizes; returns the total bytes."""
    total = 0
    for name, size in sizes.items():
        f = dest / name
        if not f.is_file():
            raise WeightsMissing(f"{f} is missing")
        if f.stat().st_size != size:
            raise WeightsMissing(f"{f} is {f.stat().st_size} bytes, the manifest says {size}")
        total += size
    return total


def _sizes(manifest: dict[str, object]) -> dict[str, int]:
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise WeightsMissing("the manifest lists no files")
    return {str(k): int(v) for k, v in files.items()}


def hub(repo: str, revision: str, dest: Path) -> Fetched:
    from huggingface_hub import snapshot_download

    start = time.monotonic()
    snapshot_download(repo_id=repo, revision=revision, local_dir=dest)
    seconds = time.monotonic() - start
    files = [p for p in dest.rglob("*") if p.is_file() and ".cache" not in p.parts]
    return Fetched("hub", len(files), sum(p.stat().st_size for p in files), seconds)


def s3(uri: str, dest: Path) -> Fetched:
    import boto3
    from boto3.s3.transfer import TransferConfig

    parsed = urlparse(uri)
    bucket, prefix = parsed.netloc, parsed.path.lstrip("/").rstrip("/") + "/"
    client = boto3.client("s3")
    config = TransferConfig(max_concurrency=16, multipart_chunksize=64 * 1024 * 1024)
    start = time.monotonic()
    body = client.get_object(Bucket=bucket, Key=prefix + MANIFEST)["Body"].read()
    sizes = _sizes(json.loads(body))
    dest.mkdir(parents=True, exist_ok=True)
    (dest / MANIFEST).write_bytes(body)
    for name in sizes:
        client.download_file(bucket, prefix + name, str(dest / name), Config=config)
    seconds = time.monotonic() - start
    return Fetched("s3", len(sizes), check(dest, sizes), seconds)


#: The pre-read: many reads in flight, so a restored volume fetches its blocks in parallel.
READ_CHUNK = 16 * 1024 * 1024
READ_THREADS = 32


def _read_range(path: Path, offset: int, n: int) -> int:
    with path.open("rb", buffering=0) as f:
        f.seek(offset)
        return len(f.read(n))


def read_all(dest: Path, sizes: dict[str, int], *, chunk: int, threads: int) -> int:
    """Read every byte of the manifest's files once, in parallel; returns the bytes read."""
    jobs = [
        (dest / n, o, min(chunk, size - o))
        for n, size in sizes.items()
        for o in range(0, size, chunk)
    ]
    with ThreadPoolExecutor(max_workers=threads) as pool:
        got = sum(pool.map(lambda j: _read_range(*j), jobs))
    if got != sum(sizes.values()):
        raise WeightsMissing(f"read {got} bytes, the manifest says {sum(sizes.values())}")
    return got


def disk(dest: Path, *, timeout_s: float = 300.0, poll_s: float = 1.0) -> Fetched:
    start = time.monotonic()
    manifest = dest / MANIFEST
    while not manifest.is_file():
        if time.monotonic() - start > timeout_s:
            raise WeightsMissing(f"{manifest} did not appear in {timeout_s:.0f} s")
        time.sleep(poll_s)
    sizes = _sizes(json.loads(manifest.read_text(encoding="utf-8")))
    check(dest, sizes)
    total = read_all(dest, sizes, chunk=READ_CHUNK, threads=READ_THREADS)
    return Fetched("disk", len(sizes), total, time.monotonic() - start)
