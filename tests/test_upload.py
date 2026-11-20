"""A finished run's three files reach the results bucket under the run's id."""

from __future__ import annotations

from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from ballast.replay.upload import FILES, parse_s3, upload_run


def test_parse_s3() -> None:
    assert parse_s3("s3://b/runs/dev/") == ("b", "runs/dev")
    assert parse_s3("s3://b") == ("b", "")
    with pytest.raises(ValueError):
        parse_s3("/local/path")


def test_upload_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    for name in FILES:
        (tmp_path / name).write_text("{}\n")
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="ballast-results-test")
        keys = upload_run(tmp_path, "s3://ballast-results-test/runs", "dev-quiet-1", client=s3)
        assert keys == [f"s3://ballast-results-test/runs/dev-quiet-1/{n}" for n in FILES]
        listed = s3.list_objects_v2(Bucket="ballast-results-test")["Contents"]
        assert sorted(o["Key"] for o in listed) == sorted(f"runs/dev-quiet-1/{n}" for n in FILES)
