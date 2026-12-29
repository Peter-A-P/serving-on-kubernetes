"""Copy a finished run's files to the results bucket, the only way out of the cluster.

Records are written to the pod's own disk while the replay runs, and copied once at the end,
so a slow or failing upload can never delay a request. A run whose upload fails still exits
non-zero, so the Job shows it.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import boto3

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

FILES = ("run.json", "records.jsonl", "result.json")


def parse_s3(url: str) -> tuple[str, str]:
    if not url.startswith("s3://"):
        raise ValueError(f"expected s3://bucket/prefix, got {url!r}")
    bucket, _, prefix = url[len("s3://") :].partition("/")
    if not bucket:
        raise ValueError(f"no bucket in {url!r}")
    return bucket, prefix.strip("/")


def upload_run(
    out_dir: Path,
    url: str,
    run_id: str,
    client: S3Client | None = None,
    names: tuple[str, ...] = FILES,
) -> list[str]:
    bucket, prefix = parse_s3(url)
    s3 = client or boto3.client("s3")
    keys: list[str] = []
    for name in names:
        key = "/".join(p for p in (prefix, run_id, name) if p)
        s3.upload_file(str(out_dir / name), bucket, key)
        keys.append(f"s3://{bucket}/{key}")
    return keys
