"""Run cold starts one after another and record each as a bundle (PLAN.md 2.8).

Driven from the session's GitHub Actions job through kubectl. Each start: no node left in the
arm's pool; scale the arm's deployment from 0 to 1 (the pod's creation is the moment the
replica was asked for); wait for the pod to be ready; send one of 06's filings from inside the
server container, so the first token is timed on the node and not over the runner's network;
record the pod, its events, the node, its NodeClaim, the container logs and the probe; scale
back to 0 and delete the NodeClaim, so the next start launches a new node.

A start that never becomes ready is recorded with its reason and counted; it is never
dropped (CLAUDE.md).
"""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Runs inside the vLLM container (python3 is the image's): one streamed request to the local
#: server, timed with the node's clock. Reads the request body on stdin, prints one JSON line.
PROBE = r"""
import json, sys, time, urllib.request
body = sys.stdin.read().encode()
req = urllib.request.Request("http://127.0.0.1:8000/v1/chat/completions", data=body,
                             headers={"Content-Type": "application/json"})
out = {"sent": time.time()}
text = []
with urllib.request.urlopen(req, timeout=600) as r:
    for raw in r:
        line = raw.decode().strip()
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        chunk = json.loads(line[6:])
        for c in chunk.get("choices", []):
            piece = c.get("delta", {}).get("content")
            if piece:
                out.setdefault("first_token", time.time())
                text.append(piece)
        if chunk.get("usage"):
            out["usage"] = chunk["usage"]
out["last_token"] = time.time()
out["answer"] = "".join(text)
print(json.dumps(out))
"""


class StartFailed(RuntimeError):
    pass


Kubectl = Callable[[Sequence[str], str | None], str]


def kubectl(args: Sequence[str], stdin: str | None = None) -> str:
    done = subprocess.run(
        ["kubectl", *args], input=stdin, capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


@dataclass(frozen=True)
class Arm:
    name: str
    namespace: str
    deployment: str
    pool: str


def _json(k: Kubectl, *args: str) -> Any:
    return json.loads(k([*args, "-o", "json"], None))


def _wait(what: str, test: Callable[[], bool], timeout_s: float, poll_s: float = 5.0) -> None:
    end = time.monotonic() + timeout_s
    while not test():
        if time.monotonic() > end:
            raise StartFailed(f"timed out after {timeout_s:.0f} s waiting for {what}")
        time.sleep(poll_s)


def _pool_nodes(k: Kubectl, pool: str) -> list[str]:
    nodes = _json(k, "get", "nodes", "-l", f"ballast.dev/pool={pool}")
    return [n["metadata"]["name"] for n in nodes["items"]]


def _pods(k: Kubectl, arm: Arm) -> list[dict[str, Any]]:
    dep = _json(k, "-n", arm.namespace, "get", "deploy", arm.deployment)
    sel = ",".join(f"{a}={b}" for a, b in dep["spec"]["selector"]["matchLabels"].items())
    items: list[dict[str, Any]] = _json(k, "-n", arm.namespace, "get", "pods", "-l", sel)["items"]
    return items


def empty(k: Kubectl, arm: Arm, timeout_s: float = 900) -> None:
    """Scale to zero, delete the pool's NodeClaims, wait until no pod and no node is left."""
    k(["-n", arm.namespace, "scale", "deploy", arm.deployment, "--replicas=0"], None)
    _wait("the pods to go", lambda: not _pods(k, arm), timeout_s)
    claims = _json(k, "get", "nodeclaims", "-l", f"karpenter.sh/nodepool={arm.pool}")
    for c in claims["items"]:
        k(["delete", "nodeclaim", c["metadata"]["name"], "--wait=false"], None)
    _wait("the nodes to go", lambda: not _pool_nodes(k, arm.pool), timeout_s)


def _ready(pod: dict[str, Any]) -> bool:
    return any(
        c.get("type") == "Ready" and c.get("status") == "True"
        for c in pod.get("status", {}).get("conditions", [])
    )


def _broken(pod: dict[str, Any]) -> str | None:
    statuses = pod.get("status", {}).get("initContainerStatuses", []) + pod.get("status", {}).get(
        "containerStatuses", []
    )
    for s in statuses:
        waiting = s.get("state", {}).get("waiting") or {}
        if waiting.get("reason") in {"CrashLoopBackOff", "ErrImagePull", "ImagePullBackOff"}:
            return f"{s['name']}: {waiting['reason']}"
        term = s.get("state", {}).get("terminated") or {}
        if s["name"] == "weights" and term and term.get("exitCode") not in (0, None):
            return f"weights exited {term.get('exitCode')}"
    return None


def _claim_events(k: Kubectl, pool: str, since: float) -> list[dict[str, Any]]:
    """Karpenter's events on the pool's NodeClaims since `since`: the failed launches too."""
    items: list[dict[str, Any]] = _json(
        k, "get", "events", "-A", "--field-selector", "involvedObject.kind=NodeClaim"
    )["items"]
    out = []
    for e in items:
        when = e.get("lastTimestamp") or e.get("eventTime") or ""
        name = str(e.get("involvedObject", {}).get("name", ""))
        if name.startswith(f"{pool}-") and when and _unix(when) >= since - 5:
            out.append(e)
    return out


def _unix(text: str) -> float:
    import datetime as dt

    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def start(k: Kubectl, arm: Arm, body: str, timeout_s: float = 2700) -> dict[str, Any]:
    """One cold start; returns its bundle. A start that fails returns a bundle with `failed`."""
    empty(k, arm)
    k(["-n", arm.namespace, "scale", "deploy", arm.deployment, "--replicas=1"], None)
    bundle: dict[str, Any] = {"arm": arm.name, "requested_unix": time.time()}
    pod: dict[str, Any] = {}
    end = time.monotonic() + timeout_s
    while True:
        pods = _pods(k, arm)
        pod = pods[0] if pods else {}
        if pod and _ready(pod):
            break
        reason = _broken(pod) if pod else None
        if reason or time.monotonic() > end:
            bundle["failed"] = reason or f"not ready after {timeout_s:.0f} s"
            break
        time.sleep(2)
    name = pod.get("metadata", {}).get("name", "")
    if "failed" not in bundle:
        out = k(
            ["-n", arm.namespace, "exec", "-i", name, "-c", "server", "--", "python3", "-c", PROBE],
            body,
        )
        bundle["probe"] = json.loads(out.strip().splitlines()[-1])
        pod = _json(k, "-n", arm.namespace, "get", "pod", name)
    bundle["pod"] = pod
    if name:
        bundle["events"] = _json(
            k,
            "-n",
            arm.namespace,
            "get",
            "events",
            "--field-selector",
            f"involvedObject.name={name}",
        )["items"]
        node_name = pod.get("spec", {}).get("nodeName")
        if node_name:
            node = _json(k, "get", "node", node_name)
            bundle["node"] = node
            claims = _json(k, "get", "nodeclaims", "-l", f"karpenter.sh/nodepool={arm.pool}")
            bundle["nodeclaim"] = next(
                (c for c in claims["items"] if c.get("status", {}).get("nodeName") == node_name),
                None,
            )
        try:
            bundle["nodeclaim_events"] = _claim_events(k, arm.pool, bundle["requested_unix"])
        except RuntimeError as e:
            bundle["nodeclaim_events"] = [{"error": str(e)}]
        logs: dict[str, str] = {}
        for c in ("weights", "server"):
            try:
                logs[c] = k(["-n", arm.namespace, "logs", name, "-c", c, "--tail=300"], None)
            except RuntimeError as e:
                logs[c] = f"(no log: {e})"
        bundle["logs"] = logs
    return bundle


def run(k: Kubectl, arm: Arm, body: str, n: int, out: Path) -> list[Path]:
    """`n` starts, each written to `out` as it finishes; ends with the pool empty."""
    out.mkdir(parents=True, exist_ok=True)
    written = []
    try:
        for i in range(n):
            bundle = start(k, arm, body)
            path = out / f"{arm.name}-{int(bundle['requested_unix'])}.json"
            path.write_text(json.dumps(bundle, indent=1), encoding="utf-8")
            written.append(path)
            print(f"{arm.name} {i + 1}/{n}: {bundle.get('failed', 'ready')} -> {path.name}")
    finally:
        empty(k, arm)
    return written
