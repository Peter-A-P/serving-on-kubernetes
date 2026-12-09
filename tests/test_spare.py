"""The warm spare (PLAN.md 2.9): one ready replica outside the scaler, on demand, that the
Service sends traffic to and the scaler does not count."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "ballast"
L4 = CHART / "values-eks-l4.yaml"


def _render(template: str, *sets: str) -> list[dict[str, Any]]:
    helm = shutil.which("helm")
    if helm is None:
        pytest.fail("helm is needed to render the chart (CI installs it)")
    argv = [helm, "template", "t", str(CHART), "-f", str(L4), "--show-only", template]
    for s in ("scaler.enabled=true", *sets):
        argv += ["--set", s]
    out = subprocess.run(argv, check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _matches(selector: dict[str, str], labels: dict[str, str]) -> bool:
    return all(labels.get(k) == v for k, v in selector.items())


def test_no_spare_unless_asked() -> None:
    assert [d["metadata"]["name"] for d in _render("templates/deployment.yaml")] == ["t-server"]


def test_the_spare_is_one_on_demand_replica_the_service_reaches() -> None:
    scaled, spare = _render("templates/deployment.yaml", "spare.enabled=true")
    [service] = _render("templates/service.yaml", "spare.enabled=true")
    assert "replicas" not in scaled["spec"]  # the scaler's
    assert spare["spec"]["replicas"] == 1
    nodes = spare["spec"]["template"]["spec"]["nodeSelector"]
    assert nodes == {"ballast.dev/pool": "serve-gpu", "karpenter.sh/capacity-type": "on-demand"}
    assert "karpenter.sh/capacity-type" not in scaled["spec"]["template"]["spec"]["nodeSelector"]
    # The measured replicas stay on the g6.xlarge; only the spare may take the g6.2xlarge the
    # pool also offers (PLAN.md 2.9, amended 2026-12-08).
    assert (
        scaled["spec"]["template"]["spec"]["nodeSelector"]["node.kubernetes.io/instance-type"]
        == "g6.xlarge"
    )
    pods = {
        d["metadata"]["name"]: d["spec"]["template"]["metadata"]["labels"] for d in (scaled, spare)
    }
    assert all(_matches(service["spec"]["selector"], labels) for labels in pods.values())
    # Each deployment owns its own pods only.
    assert not _matches(scaled["spec"]["selector"]["matchLabels"], pods["t-server-spare"])
    assert not _matches(spare["spec"]["selector"]["matchLabels"], pods["t-server"])


def test_the_scaler_does_not_count_the_spare() -> None:
    [so] = _render("templates/scaledobject.yaml", "spare.enabled=true")
    queries = [t["metadata"]["query"] for t in so["spec"]["triggers"] if t["type"] == "prometheus"]
    assert len(queries) == 2
    assert all('ballast_dev_role!="spare"' in q for q in queries)
