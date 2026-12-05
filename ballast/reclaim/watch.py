"""Capacity samples through a reclaim run, and the run's cluster record.

`watch` writes one JSON line every few seconds until a stop file appears: the ready replicas of
the scaled deployment and of the spare, the scaler's desired count, and the serve-gpu nodes
with their capacity type and readiness. `recovery.capacity` reads them.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ballast.coldstart.run import Kubectl
from ballast.reclaim.kill import POOL, _ready


def _get(k: Kubectl, *args: str) -> Any:
    return json.loads(k([*args, "-o", "json"], None))


def _deploy(k: Kubectl, namespace: str, name: str) -> Mapping[str, Any]:
    items = _get(k, "-n", namespace, "get", "deploy", "--field-selector", f"metadata.name={name}")
    return items["items"][0] if items["items"] else {}


def sample(k: Kubectl, *, namespace: str, deployment: str) -> dict[str, Any]:
    scaled = _deploy(k, namespace, deployment)
    spare = _deploy(k, namespace, f"{deployment}-spare")
    nodes = _get(k, "get", "nodes", "-l", f"ballast.dev/pool={POOL}")["items"]
    return {
        "t": time.time(),
        "scaled_ready": int(scaled.get("status", {}).get("readyReplicas") or 0),
        "scaled_desired": int(scaled.get("spec", {}).get("replicas") or 0),
        "spare_ready": int(spare.get("status", {}).get("readyReplicas") or 0),
        "nodes": [
            {
                "name": n["metadata"]["name"],
                "capacity_type": n["metadata"]["labels"].get("karpenter.sh/capacity-type"),
                "instance": str(n.get("spec", {}).get("providerID", "")).rsplit("/", 1)[-1],
                "ready": _ready(n),
                "unschedulable": bool(n.get("spec", {}).get("unschedulable")),
            }
            for n in nodes
        ],
    }


def watch(
    k: Kubectl,
    *,
    namespace: str,
    deployment: str,
    out: Path,
    stop: Path,
    every_s: float = 5.0,
    max_s: float = 3 * 3600,
) -> int:
    """Append samples to `out` until `stop` exists; returns how many were written."""
    n = 0
    end = time.monotonic() + max_s
    with out.open("a", encoding="utf-8") as fh:
        while not stop.exists() and time.monotonic() < end:
            try:
                s = sample(k, namespace=namespace, deployment=deployment)
            except (RuntimeError, ValueError) as e:  # one failed read is a gap, not the end
                s = {"t": time.time(), "error": str(e)}
            fh.write(json.dumps(s) + "\n")
            fh.flush()
            n += 1
            time.sleep(every_s)
    return n
