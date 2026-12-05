"""Pick the node to reclaim and send it the notice through AWS Fault Injection Service.

The node is chosen by the sealed rule (`schedule.TARGET_RULE`) from what the cluster shows at
the sealed moment. FIS's `aws:ec2:send-spot-instance-interruptions` sends the instance the
two-minute interruption notice and then AWS reclaims it, as it would a real reclaim; the
experiment template is made for this one instance and deleted after.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

POOL = "serve-gpu"


class Fis(Protocol):
    def create_experiment_template(self, **kwargs: Any) -> dict[str, Any]: ...
    def start_experiment(self, **kwargs: Any) -> dict[str, Any]: ...
    def get_experiment(self, **kwargs: Any) -> dict[str, Any]: ...
    def delete_experiment_template(self, **kwargs: Any) -> dict[str, Any]: ...


def _ready(obj: Mapping[str, Any]) -> bool:
    return any(
        c.get("type") == "Ready" and c.get("status") == "True"
        for c in obj.get("status", {}).get("conditions", [])
    )


def target(
    nodes: Sequence[Mapping[str, Any]], pods: Sequence[Mapping[str, Any]]
) -> Mapping[str, Any] | None:
    """The sealed rule: the oldest ready spot node of serve-gpu holding a ready scaled replica."""
    holding = {
        p.get("spec", {}).get("nodeName")
        for p in pods
        if p.get("metadata", {}).get("labels", {}).get("ballast.dev/role") == "scaled" and _ready(p)
    }
    spot = [
        n
        for n in nodes
        if n["metadata"].get("labels", {}).get("ballast.dev/pool") == POOL
        and n["metadata"].get("labels", {}).get("karpenter.sh/capacity-type") == "spot"
        and _ready(n)
        and n["metadata"]["name"] in holding
    ]
    if not spot:
        return None
    return min(spot, key=lambda n: (n["metadata"]["creationTimestamp"], n["metadata"]["name"]))


def instance_id(node: Mapping[str, Any]) -> str:
    """The EC2 instance behind a node, from its provider ID (aws:///<zone>/<id>)."""
    pid = str(node.get("spec", {}).get("providerID", ""))
    iid = pid.rsplit("/", 1)[-1]
    if not iid.startswith("i-"):
        raise ValueError(f"not an EC2 provider ID: {pid!r}")
    return iid


def interrupt(
    fis: Fis,
    *,
    role_arn: str,
    instance_arn: str,
    run_id: str,
    timeout_s: float = 600,
    poll_s: float = 5,
) -> dict[str, Any]:
    """Send the notice to one instance; returns the experiment as FIS recorded it."""
    template = fis.create_experiment_template(
        clientToken=f"ballast-{run_id}",
        description=f"ballast reclaim {run_id}",
        roleArn=role_arn,
        stopConditions=[{"source": "none"}],
        targets={
            "node": {
                "resourceType": "aws:ec2:spot-instance",
                "resourceArns": [instance_arn],
                "selectionMode": "ALL",
            }
        },
        actions={
            "notice": {
                "actionId": "aws:ec2:send-spot-instance-interruptions",
                "parameters": {"durationBeforeInterruption": "PT2M"},
                "targets": {"SpotInstances": "node"},
            }
        },
        tags={"project": "ballast", "Name": f"ballast-reclaim-{run_id}"},
    )["experimentTemplate"]
    try:
        started = fis.start_experiment(
            clientToken=f"ballast-{run_id}-start",
            experimentTemplateId=template["id"],
            tags={"project": "ballast"},
        )["experiment"]
        end = time.monotonic() + timeout_s
        exp: dict[str, Any] = started
        while exp.get("state", {}).get("status") not in {"completed", "stopped", "failed"}:
            if time.monotonic() > end:
                break
            time.sleep(poll_s)
            exp = fis.get_experiment(id=started["id"])["experiment"]
        return exp
    finally:
        fis.delete_experiment_template(id=template["id"])


def notice_unix(experiment: Mapping[str, Any]) -> float:
    """When the notice went out: the action's start, else the experiment's."""
    action = experiment.get("actions", {}).get("notice", {})
    when = action.get("startTime") or experiment.get("startTime")
    if when is None:
        raise ValueError("the experiment has no start time")
    return float(when.timestamp()) if hasattr(when, "timestamp") else float(when)
