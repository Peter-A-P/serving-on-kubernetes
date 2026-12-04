"""The cold-start timeline gives the five intervals in order and refuses a missing event."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from ballast.coldstart import timeline


def _bundle(
    server_pull: str = 'Successfully pulled image "v" in 4m30.5s (4m31s including waiting)',
) -> dict[str, Any]:
    return {
        "arm": "s3",
        "pod": {
            "metadata": {"creationTimestamp": "2026-12-04T10:00:00Z"},
            "status": {
                "conditions": [
                    {
                        "type": "PodScheduled",
                        "status": "True",
                        "lastTransitionTime": "2026-12-04T10:01:30Z",
                    },
                    {
                        "type": "Ready",
                        "status": "True",
                        "lastTransitionTime": "2026-12-04T10:10:00Z",
                    },
                ],
                "initContainerStatuses": [
                    {
                        "name": "weights",
                        "state": {
                            "terminated": {
                                "exitCode": 0,
                                "startedAt": "2026-12-04T10:01:40Z",
                                "finishedAt": "2026-12-04T10:02:40Z",
                            }
                        },
                    }
                ],
                "containerStatuses": [
                    {"name": "server", "state": {"running": {"startedAt": "2026-12-04T10:07:20Z"}}}
                ],
            },
        },
        "events": [
            {
                "reason": "Pulled",
                "involvedObject": {"fieldPath": "spec.initContainers{weights}"},
                "message": 'Successfully pulled image "cpu" in 8.5s (8.5s including waiting)',
            },
            {
                "reason": "Pulled",
                "involvedObject": {"fieldPath": "spec.containers{server}"},
                "message": server_pull,
            },
        ],
        "node": {
            "metadata": {
                "labels": {
                    "karpenter.sh/capacity-type": "spot",
                    "node.kubernetes.io/instance-type": "g6.xlarge",
                    "topology.kubernetes.io/zone": "us-east-1a",
                }
            }
        },
        "nodeclaim": {"metadata": {"creationTimestamp": "2026-12-04T10:00:40Z"}},
        "probe": {"sent": 1796378402.0, "first_token": 1796378402.75},
    }


def test_a_recorded_start_gives_the_five_intervals() -> None:
    t = timeline.build(_bundle())
    assert t.node_s == 90
    assert (t.capacity_s, t.launch_s) == (40, 50)  # failed launches, then the one that worked
    assert t.image_s == pytest.approx(270.5)
    assert t.weights_s == pytest.approx(68.5)  # 8.5 s pull, 60 s run
    assert t.load_s == 160
    assert t.first_token_s == pytest.approx(0.75)
    assert t.total_s == pytest.approx(600.75)
    parts = t.node_s + t.image_s + t.weights_s + t.load_s + t.first_token_s
    assert t.other_s == pytest.approx(t.total_s - parts)
    assert t.other_s >= 0
    assert (t.capacity_type, t.image_present) == ("spot", False)


def test_an_image_already_on_the_node_counts_zero_and_says_so() -> None:
    t = timeline.build(_bundle('Container image "v" already present on machine'))
    assert t.image_s == 0
    assert t.image_present


@pytest.mark.parametrize(
    "remove",
    ["server_pull", "ready", "scheduled", "weights_status", "probe", "node", "created"],
)
def test_a_missing_event_is_refused_not_read_as_zero(remove: str) -> None:
    b = copy.deepcopy(_bundle())
    status = b["pod"]["status"]
    if remove == "server_pull":
        b["events"] = b["events"][:1]
    elif remove == "ready":
        status["conditions"] = status["conditions"][:1]
    elif remove == "scheduled":
        status["conditions"] = status["conditions"][1:]
    elif remove == "weights_status":
        status["initContainerStatuses"] = []
    elif remove == "probe":
        del b["probe"]["first_token"]
    elif remove == "node":
        b["node"] = {}
    elif remove == "created":
        del b["pod"]["metadata"]["creationTimestamp"]
    with pytest.raises(timeline.MissingEvent):
        timeline.build(b)


def test_a_failed_weights_container_is_refused() -> None:
    b = _bundle()
    b["pod"]["status"]["initContainerStatuses"][0]["state"]["terminated"]["exitCode"] = 1
    with pytest.raises(timeline.MissingEvent):
        timeline.build(b)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("4m30.5s", 270.5), ("850ms", 0.85), ("1h2m3s", 3723.0), ("12.25s", 12.25)],
)
def test_go_durations(text: str, seconds: float) -> None:
    assert timeline.go_duration(text) == pytest.approx(seconds)


def test_median_ci_brackets_the_median() -> None:
    med, lo, hi = timeline.median_ci([10.0, 11.0, 12.0, 13.0, 40.0])
    assert lo <= med <= hi
    assert med == 12.0
