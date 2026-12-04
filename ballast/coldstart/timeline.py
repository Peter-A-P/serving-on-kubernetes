"""The five intervals of a cold start, from what Kubernetes and the probe recorded (PLAN.md 2.8).

A start is recorded as a bundle (`ballast/coldstart/run.py`): the pod, its events, its node, the
node's NodeClaim and the first request's timings. From it:

- **asked**: the pod's creation, the moment the replica was asked for (the scaler's decision,
  or the run's scale-up). Every interval is inside asked to first token.
- **node**: asked to the pod being scheduled, which needs a node that is ready and advertises
  its GPU. Split in two: **capacity**, asked to the creation of the NodeClaim that launched
  (Karpenter's failed launches before it, when EC2 had no g6.xlarge to give), and **launch**,
  that NodeClaim to the pod scheduled (the instance's boot and join, the device plugin).
- **image**: the server image's pull, as the kubelet timed it; zero when it was already on
  the node, which the kubelet says in so many words.
- **weights**: the weights init container: its own image's pull, then its run
  (`ballast/coldstart/fetch.py`).
- **load**: the server container's start to the pod being ready (vLLM loads the weights,
  compiles, captures graphs and allocates its cache, then answers /health).
- **first token**: the first request, sent once the pod was ready, to its first token.

`total` is asked to ready plus the first token, what a request waiting for this replica would
have seen; `other` is what the five do not cover (scheduling gaps, container starts). A bundle
missing any of these events is refused, never read as zero.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

INTERVALS = (
    "node_s",
    "capacity_s",
    "launch_s",
    "image_s",
    "weights_s",
    "load_s",
    "first_token_s",
    "total_s",
    "other_s",
)
SERVER = "server"
WEIGHTS = "weights"

_PULLED = re.compile(r'Successfully pulled image "[^"]+" in ([0-9hms.µu]+)')
_DURATION = re.compile(r"([0-9.]+)(h|ms|us|µs|m|s)")
_UNIT = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 1e-3, "us": 1e-6, "µs": 1e-6}


class MissingEvent(ValueError):
    """The bundle lacks an event a cold start must have."""


@dataclass(frozen=True)
class Timeline:
    arm: str
    capacity_type: str
    instance_type: str
    zone: str
    image_present: bool
    node_s: float
    capacity_s: float
    launch_s: float
    image_s: float
    weights_s: float
    load_s: float
    first_token_s: float
    total_s: float
    other_s: float


def go_duration(text: str) -> float:
    """Seconds in a Go duration such as `1m2.5s` or `850ms`, as the kubelet writes them."""
    parts = _DURATION.findall(text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise ValueError(f"not a Go duration: {text!r}")
    return sum(float(n) * _UNIT[u] for n, u in parts)


def _ts(value: object, what: str) -> float:
    if not isinstance(value, str) or not value:
        raise MissingEvent(f"no time for {what}")
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _condition(pod: Mapping[str, Any], kind: str) -> float:
    for c in pod.get("status", {}).get("conditions", []):
        if c.get("type") == kind and c.get("status") == "True":
            return _ts(c.get("lastTransitionTime"), f"pod condition {kind}")
    raise MissingEvent(f"the pod never reached {kind}")


def _pull_s(events: Sequence[Mapping[str, Any]], container: str, init: bool) -> tuple[float, bool]:
    """The kubelet's pull time for a container's image, and whether it was already there."""
    path = f"spec.{'initContainers' if init else 'containers'}{{{container}}}"
    for e in events:
        if e.get("involvedObject", {}).get("fieldPath") != path:
            continue
        message = str(e.get("message", ""))
        if e.get("reason") == "Pulled" and "already present on machine" in message:
            return 0.0, True
        m = _PULLED.search(message)
        if e.get("reason") == "Pulled" and m:
            return go_duration(m.group(1)), False
    raise MissingEvent(f"no Pulled event for {path}")


def _status(pod: Mapping[str, Any], name: str, init: bool) -> Mapping[str, Any]:
    key = "initContainerStatuses" if init else "containerStatuses"
    for s in pod.get("status", {}).get(key, []):
        if s.get("name") == name:
            return dict(s)
    raise MissingEvent(f"no status for container {name}")


def build(bundle: Mapping[str, Any]) -> Timeline:
    """The intervals of one recorded start. Refuses a bundle with a missing event."""
    pod = bundle.get("pod") or {}
    events = bundle.get("events") or []
    node = bundle.get("node") or {}
    probe = bundle.get("probe") or {}
    asked = _ts(pod.get("metadata", {}).get("creationTimestamp"), "the pod's creation")
    scheduled = _condition(pod, "PodScheduled")
    ready = _condition(pod, "Ready")
    image_s, present = _pull_s(events, SERVER, init=False)
    weights_pull, _ = _pull_s(events, WEIGHTS, init=True)
    done = _status(pod, WEIGHTS, init=True).get("state", {}).get("terminated") or {}
    if done.get("exitCode") != 0:
        raise MissingEvent("the weights init container did not finish cleanly")
    weights_s = (
        weights_pull
        + _ts(done.get("finishedAt"), "weights finished")
        - _ts(done.get("startedAt"), "weights started")
    )
    server = _status(pod, SERVER, init=False)
    running = server.get("state", {}).get("running") or {}
    load_s = ready - _ts(running.get("startedAt"), "server started")
    if "sent" not in probe or "first_token" not in probe:
        raise MissingEvent("the probe has no first token")
    first_token_s = float(probe["first_token"]) - float(probe["sent"])
    node_s = scheduled - asked
    total_s = ready - asked + first_token_s
    labels = node.get("metadata", {}).get("labels", {})
    if not labels:
        raise MissingEvent("no node recorded")
    claim = bundle.get("nodeclaim") or {}
    claimed = _ts(claim.get("metadata", {}).get("creationTimestamp"), "the NodeClaim's creation")
    capacity_s = max(0.0, claimed - asked)
    return Timeline(
        arm=str(bundle.get("arm", "")),
        capacity_type=str(labels.get("karpenter.sh/capacity-type", "")),
        instance_type=str(labels.get("node.kubernetes.io/instance-type", "")),
        zone=str(labels.get("topology.kubernetes.io/zone", "")),
        image_present=present,
        node_s=node_s,
        capacity_s=capacity_s,
        launch_s=node_s - capacity_s,
        image_s=image_s,
        weights_s=weights_s,
        load_s=load_s,
        first_token_s=first_token_s,
        total_s=total_s,
        other_s=total_s - (node_s + image_s + weights_s + load_s + first_token_s),
    )


def median_ci(
    values: Sequence[float], *, level: float = 0.95, reps: int = 10_000, seed: int = 0
) -> tuple[float, float, float]:
    """The median and a percentile bootstrap interval for it."""
    x = np.asarray(values, dtype=np.float64)
    if x.size == 0:
        raise ValueError("no values")
    rng = np.random.default_rng(seed)
    boots = np.median(rng.choice(x, size=(reps, x.size), replace=True), axis=1)
    lo, hi = np.quantile(boots, [(1 - level) / 2, (1 + level) / 2])
    return float(np.median(x)), float(lo), float(hi)
