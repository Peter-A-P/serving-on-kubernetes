"""The reclaim: the schedule is sealed and deterministic, the node is picked by the sealed rule,
the notice goes to that one instance, and recovery is read from the records without
dropping a failure or an unplanned reclaim."""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path
from typing import Any

import pytest

from ballast import scaler
from ballast.reclaim import kill, recovery, schedule


def _seal(path: Path) -> dict[str, Any]:
    return schedule.seal(
        sealed_on=dt.date(2026, 12, 4),
        window="ramp",
        p=0.03,
        replay_seed=20261107,
        notice_at_s=1200,
        compare_s=900,
        order_seed=20261204,
        runs_per_arm=2,
        path=path,
    )


# The schedule


def test_each_session_runs_every_arm_once_in_a_drawn_order() -> None:
    sessions = schedule.plan(seed=20261204, runs_per_arm=2)
    assert len(sessions) == 2
    assert all(sorted(s) == sorted(schedule.ARMS) for s in sessions)
    assert sessions == schedule.plan(seed=20261204, runs_per_arm=2)


def test_the_seal_is_written_once_and_an_edit_is_caught(tmp_path: Path) -> None:
    path = tmp_path / "reclaim.json"
    _seal(path)
    with pytest.raises(FileExistsError):
        _seal(path)
    data = json.loads(path.read_text())
    data["notice_at_s"] = 900
    path.write_text(json.dumps(data))
    with pytest.raises(schedule.ScheduleBroken, match="edited"):
        schedule.read(path)


def test_a_session_outside_the_schedule_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "reclaim.json"
    _seal(path)
    assert sorted(schedule.session_arms(2, path)) == sorted(schedule.ARMS)
    with pytest.raises(schedule.ScheduleBroken):
        schedule.session_arms(3, path)
    whole = schedule.session_arms(1, path)
    assert schedule.session_arms(1, path, part=1) + schedule.session_arms(1, path, part=2) == whole
    with pytest.raises(schedule.ScheduleBroken):
        schedule.session_arms(1, path, part=3)


def test_arms_run_again_keep_the_sealed_order_and_unknown_arms_are_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "reclaim.json"
    _seal(path)
    order = schedule.session_arms(2, path)
    again = schedule.rerun_arms(2, list(reversed(order[1:])), path)
    assert again == order[1:]
    for bad in (["spot"], [order[0], order[0]], []):
        with pytest.raises(schedule.ScheduleBroken):
            schedule.rerun_arms(2, bad, path)


def test_the_reclaim_seal_is_a_plan_amendment_file() -> None:
    assert "seal/reclaim.json" in scaler.AMENDMENT_FILES


def test_the_committed_seal_holds() -> None:
    sealed = schedule.read(Path(__file__).resolve().parents[1] / "seal" / "reclaim.json")
    assert (sealed["configuration"], sealed["window"], sealed["notice_at_s"]) == ("C", "ramp", 1200)


# The target


def _node(name: str, created: str, kind: str = "spot", ready: bool = True) -> dict[str, Any]:
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": created,
            "labels": {"ballast.dev/pool": "serve-gpu", "karpenter.sh/capacity-type": kind},
        },
        "spec": {"providerID": f"aws:///us-east-1a/i-{name}"},
        "status": {"conditions": [{"type": "Ready", "status": str(ready)}]},
    }


def _pod(node: str, role: str = "scaled", ready: bool = True) -> dict[str, Any]:
    return {
        "metadata": {"labels": {"ballast.dev/role": role}},
        "spec": {"nodeName": node},
        "status": {"conditions": [{"type": "Ready", "status": str(ready)}]},
    }


def test_the_oldest_spot_node_holding_a_scaled_replica_is_picked() -> None:
    nodes = [
        _node("young", "2026-12-04T10:05:00Z"),
        _node("old", "2026-12-04T10:00:00Z"),
        _node("ondemand", "2026-12-04T09:00:00Z", kind="on-demand"),
        _node("spareonly", "2026-12-04T09:30:00Z"),
        _node("notready", "2026-12-04T09:10:00Z", ready=False),
    ]
    pods = [
        _pod("young"),
        _pod("old"),
        _pod("ondemand"),
        _pod("spareonly", role="spare"),
        _pod("notready"),
    ]
    picked = kill.target(nodes, pods)
    assert picked is not None and picked["metadata"]["name"] == "old"
    assert kill.instance_id(picked) == "i-old"


def test_no_spot_node_means_no_reclaim() -> None:
    nodes = [_node("od", "2026-12-04T10:00:00Z", kind="on-demand")]
    assert kill.target(nodes, [_pod("od")]) is None
    assert kill.target([_node("a", "2026-12-04T10:00:00Z")], [_pod("a", ready=False)]) is None


class FakeFis:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail
        self.polls = 0

    def create_experiment_template(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(("create", kw))
        return {"experimentTemplate": {"id": "EXT1"}}

    def start_experiment(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(("start", kw))
        if self.fail:
            raise RuntimeError("AccessDenied")
        return {"experiment": {"id": "EXP1", "state": {"status": "running"}}}

    def get_experiment(self, **kw: Any) -> dict[str, Any]:
        self.polls += 1
        status = "completed" if self.polls >= 2 else "running"
        start = dt.datetime(2026, 12, 4, 10, 20, tzinfo=dt.UTC)
        return {
            "experiment": {
                "id": "EXP1",
                "state": {"status": status},
                "actions": {"notice": {"startTime": start}},
            }
        }

    def delete_experiment_template(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(("delete", kw))
        return {}


def test_the_notice_goes_to_that_one_instance_with_two_minutes() -> None:
    fis = FakeFis()
    exp = kill.interrupt(fis, role_arn="arn:role", instance_arn="arn:i-1", run_id="r", poll_s=0)
    create = fis.calls[0][1]
    assert create["targets"]["node"]["resourceArns"] == ["arn:i-1"]
    action = create["actions"]["notice"]
    assert action["actionId"] == "aws:ec2:send-spot-instance-interruptions"
    assert action["parameters"] == {"durationBeforeInterruption": "PT2M"}
    assert exp["state"]["status"] == "completed"
    assert kill.notice_unix(exp) == dt.datetime(2026, 12, 4, 10, 20, tzinfo=dt.UTC).timestamp()
    assert fis.calls[-1] == ("delete", {"id": "EXT1"})


def test_the_template_is_deleted_even_when_the_experiment_fails() -> None:
    fis = FakeFis(fail=True)
    with pytest.raises(RuntimeError):
        kill.interrupt(fis, role_arn="r", instance_arn="a", run_id="x", poll_s=0)
    assert fis.calls[-1] == ("delete", {"id": "EXT1"})


# Recovery

T0 = 1_796_400_000.0  # the replay's clock zero, wall time
NOTICE = T0 + 1200


def _samples(counts: list[tuple[float, int]], spare: int = 0) -> list[dict[str, Any]]:
    return [{"t": NOTICE + dt_, "scaled_ready": n, "spare_ready": spare} for dt_, n in counts]


def test_seconds_to_full_capacity_is_from_the_notice_to_the_count_before_it() -> None:
    s = _samples([(-10, 2), (60, 2), (130, 1), (400, 1), (700, 2), (800, 2)])
    assert recovery.capacity(s, NOTICE) == (2, 700, 1)


def test_capacity_that_never_fell_recovered_at_once_and_never_back_is_none() -> None:
    assert recovery.capacity(_samples([(-5, 1), (100, 2)]), NOTICE)[1] == 0
    assert recovery.capacity(_samples([(-5, 2), (100, 1), (200, 1)]), NOTICE)[1] is None


def test_a_failed_read_is_a_gap_not_zero_capacity() -> None:
    s = [*_samples([(-5, 1), (100, 1)]), {"t": NOTICE + 50, "error": "timeout"}]
    assert recovery.capacity(s, NOTICE) == (1, 0, 1)


def _rec(sent_s: float, ok: bool = True, took: float = 2.0) -> dict[str, Any]:
    return {"sent_s": sent_s, "done_s": sent_s + took, "ok": ok}


def test_failures_after_the_notice_are_counted_and_slow_the_p95() -> None:
    records = [_rec(1000 + i) for i in range(100)] + [
        _rec(1200 + i, ok=i % 10 != 0) for i in range(100)
    ]
    r = recovery.recovery(
        records,
        started_unix=T0,
        kill={"notice_unix": NOTICE, "instance_id": "i-1"},
        samples=_samples([(-5, 1), (30, 0), (600, 1)]),
        instances={"i-1": recovery.SPOT_TERMINATION},
        span_s=900,
    )
    assert (r.reclaimed, r.notice_s, r.seconds_to_full) == (True, 1200, 600)
    assert (r.sent_after, r.failed_after, r.failed_total) == (100, 10, 10)
    assert r.p95_before_s == 2.0 and math.isinf(r.p95_after_s)
    assert r.unplanned == ()


def test_an_unplanned_reclaim_is_reported_and_a_skipped_kill_is_not_a_reclaim() -> None:
    r = recovery.recovery(
        [_rec(5)],
        started_unix=T0,
        kill={"skipped": "no spot node"},
        samples=[],
        instances={"i-9": recovery.SPOT_TERMINATION, "i-2": "Client.UserInitiatedShutdown"},
        span_s=900,
    )
    assert r.reclaimed is False
    assert r.unplanned == ("i-9",)


def test_the_wilson_interval_brackets_the_share() -> None:
    lo, hi = recovery.wilson(10, 100)
    assert lo < 0.1 < hi
    assert recovery.wilson(0, 50)[0] == 0.0
