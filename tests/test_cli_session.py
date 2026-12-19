"""The session commands the workflows call, end to end against moto: a second session is
refused, a refusal exits non-zero so the workflow stops before `terraform apply`, a resource
left behind fails `session close` and keeps the lock, and the watchdog leaves a live session
alone."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from moto import mock_aws
from typer.testing import CliRunner

from ballast import session as s
from ballast.cli import app

STATE = "ballast-state-test"
RESULTS = "ballast-results-test"
runner = CliRunner()


class Spent:
    def __init__(self, usd: float) -> None:
        self.usd = usd

    def project_to_date_usd(self, today: dt.date) -> float:
        return self.usd


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    for k, v in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_DEFAULT_REGION": "us-east-1",
        "BALLAST_STATE_BUCKET": STATE,
        "BALLAST_RESULTS_BUCKET": RESULTS,
        "GITHUB_OUTPUT": str(tmp_path / "out"),
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=STATE)
        client.create_bucket(Bucket=RESULTS)
        yield tmp_path / "out"


def _spend(monkeypatch: pytest.MonkeyPatch, usd: float) -> None:
    monkeypatch.setattr(s, "CostExplorerSpend", lambda client: Spent(usd))


def test_open_writes_the_lock_and_hands_its_id_to_the_workflow(
    aws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spend(monkeypatch, 0.0)
    result = runner.invoke(
        app, ["session", "open", "--estimate-usd", "1.5", "--purpose", "cpu dry run"]
    )
    assert result.exit_code == 0, result.output
    lock = json.loads(result.output)
    assert f"session_id={lock['session_id']}" in aws.read_text()
    shown = runner.invoke(app, ["session", "show"])
    assert lock["session_id"] in shown.output


def test_a_second_session_is_refused_with_a_failing_exit(
    aws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spend(monkeypatch, 0.0)
    assert (
        runner.invoke(app, ["session", "open", "--estimate-usd", "1", "--purpose", "a"]).exit_code
        == 0
    )
    second = runner.invoke(app, ["session", "open", "--estimate-usd", "1", "--purpose", "b"])
    assert second.exit_code == 2
    assert "REFUSED" in second.output


def test_the_budget_refusal_stops_the_workflow(aws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _spend(monkeypatch, 139.0)
    result = runner.invoke(app, ["session", "open", "--estimate-usd", "2", "--purpose", "x"])
    assert result.exit_code == 2
    assert "would pass the cap" in result.output
    assert runner.invoke(app, ["session", "show"]).output.strip() == "no lock"


def test_close_fails_and_keeps_the_lock_while_an_instance_is_left(
    aws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spend(monkeypatch, 0.0)
    runner.invoke(app, ["session", "open", "--estimate-usd", "1", "--purpose", "x"])
    ec2 = boto3.client("ec2", region_name="us-east-1")
    ami = ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]
    ec2.run_instances(
        ImageId=ami,
        MinCount=1,
        MaxCount=1,
        TagSpecifications=[
            {"ResourceType": "instance", "Tags": [{"Key": "project", "Value": "ballast"}]}
        ],
    )
    closed = runner.invoke(app, ["session", "close"])
    assert closed.exit_code == 1
    assert "ec2:instance" in closed.output
    assert runner.invoke(app, ["teardown", "check"]).exit_code == 1
    assert runner.invoke(app, ["session", "show"]).output.strip() != "no lock"

    # A live lock: the watchdog does not touch the session's instance.
    watched = runner.invoke(app, ["teardown", "watchdog"])
    assert watched.exit_code == 0
    assert "is live until" in watched.output
    assert runner.invoke(app, ["teardown", "check"]).exit_code == 1


def test_close_on_a_clean_account_drops_the_lock(
    aws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _spend(monkeypatch, 0.0)
    runner.invoke(app, ["session", "open", "--estimate-usd", "1", "--purpose", "x"])
    closed = runner.invoke(app, ["session", "close"])
    assert closed.exit_code == 0, closed.output
    assert runner.invoke(app, ["session", "show"]).output.strip() == "no lock"


def test_the_buckets_must_be_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BALLAST_STATE_BUCKET", raising=False)
    result = runner.invoke(app, ["session", "show"])
    assert result.exit_code != 0
