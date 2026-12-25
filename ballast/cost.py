"""What a replay window cost: the machines that were up during it, at the dated prices.

PLAN.md 2.4: a configuration's cost is what was billed over the replay window, from the
machines that were actually up (the node ledger, `deploy/eks/ledger.sh`, every 15 s) and the
dated price file (`ballast cost prices`, read from AWS on the run day), never an estimate from
utilisation. A machine with no price stops the computation rather than costing zero.

What each configuration pays (PLAN.md 2.6, amended 2026-12-19):

- **A**, one machine left on: its GPU machine, with that machine's disk and public address.
  No control plane and no system nodes, since a machine left on needs neither. A machine an
  earlier configuration left behind in the same session, idle until Karpenter removes it, is
  not A's: A pays for the machines that held its server (`serving`).
- **B, C and D**, a cluster: every GPU machine that was up, the two system nodes (Karpenter,
  KEDA, Prometheus, CoreDNS; the replay client's half core rides along and is not taken out),
  every node's disk and address, and the EKS control plane.

EC2 bills Linux by the second, so a machine costs its seconds inside the window. The ledger
sees a node every 15 s; a node is up from its creation time to the last sample that saw it.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from mypy_boto3_ec2 import EC2Client
    from mypy_boto3_pricing import PricingClient

CLUSTER_CONFIGURATIONS = frozenset({"B", "C", "D"})
GPU_POOL = "serve-gpu"
SYSTEM_POOL = "system"

#: Disk per node, GiB: the serve node class's root volume (deploy/eks/nodepools.yaml) and
#: the EKS managed node group's default for the system nodes.
ROOT_GIB = {GPU_POOL: 100, SYSTEM_POOL: 20}
#: Which instance types the price file covers: the GPU pool's and the system group's.
PRICED_TYPES = ("g6.xlarge", "g6.2xlarge", "t3.large", "t3a.large")
SPOT_TYPES = ("g6.xlarge", "g6.2xlarge")


class MissingPrice(KeyError):
    """A machine was up that the price file has no price for."""


class SpotPoint(BaseModel):
    model_config = ConfigDict(frozen=True)

    instance_type: str
    zone: str
    at: dt.datetime
    usd_per_hour: float


class Prices(BaseModel):
    """A dated price file. Spot is a history (EC2 changes it), on demand a list price."""

    model_config = ConfigDict(frozen=True)

    read_on: dt.date
    region: str
    on_demand: dict[str, float]
    spot: tuple[SpotPoint, ...]
    #: EKS standard support, per cluster-hour (AWS pricing page).
    eks_per_hour: float
    #: Each public IPv4 address, per hour (VPC pricing, since 2024-02).
    ipv4_per_hour: float
    #: gp3, per GiB-month (730 hours).
    gp3_per_gib_month: float
    sources: dict[str, str]

    def spot_at(self, instance_type: str, zone: str, at: dt.datetime) -> float:
        """The spot price in force at `at`: the latest point at or before it."""
        points = [
            p
            for p in self.spot
            if p.instance_type == instance_type and p.zone == zone and p.at <= at
        ]
        if not points:
            raise MissingPrice(f"no spot price for {instance_type} in {zone} at {at.isoformat()}")
        return max(points, key=lambda p: p.at).usd_per_hour

    def hourly(self, node: NodeSpan, at: dt.datetime) -> float:
        if node.capacity == "spot":
            return self.spot_at(node.instance_type, node.zone, at)
        if node.instance_type not in self.on_demand:
            raise MissingPrice(f"no on-demand price for {node.instance_type}")
        return self.on_demand[node.instance_type]


@dataclass(frozen=True)
class NodeSpan:
    name: str
    instance_type: str
    #: "spot" or "on-demand" (the ledger reads EKS's ON_DEMAND as on-demand).
    capacity: str
    zone: str
    pool: str
    up_from: dt.datetime
    last_seen: dt.datetime

    def seconds_in(self, start: dt.datetime, end: dt.datetime) -> float:
        lo, hi = max(self.up_from, start), min(self.last_seen, end)
        return max(0.0, (hi - lo).total_seconds())


def _time(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def spans(ledger: Iterable[Mapping[str, Any]]) -> list[NodeSpan]:
    """Each node the ledger saw, from its creation to the last sample that saw it."""
    seen: dict[str, dict[str, Any]] = {}
    for sample in ledger:
        t = _time(str(sample["t"]))
        for n in sample["nodes"]:
            got = seen.setdefault(n["name"], {**n, "last": t})
            got["last"] = max(got["last"], t)
    out = []
    for name, n in sorted(seen.items()):
        capacity = str(n.get("capacity") or "").lower().replace("_", "-")
        if capacity not in ("spot", "on-demand"):
            raise MissingPrice(f"node {name} has no capacity type in the ledger")
        out.append(
            NodeSpan(
                name=name,
                instance_type=str(n["type"]),
                capacity=capacity,
                zone=str(n["zone"]),
                pool=str(n.get("pool") or ""),
                up_from=_time(str(n["created"])),
                last_seen=n["last"],
            )
        )
    return out


def read_ledger(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def serving(
    ledger: Iterable[Mapping[str, Any]], *, start: dt.datetime, end: dt.datetime
) -> frozenset[str]:
    """The nodes that held a ready server pod at some sample inside the window."""
    return frozenset(
        str(p["node"])
        for sample in ledger
        if start <= _time(str(sample["t"])) <= end
        for p in sample.get("pods", [])
        if p.get("ready") and p.get("node")
    )


class Cost(BaseModel):
    model_config = ConfigDict(frozen=True)

    configuration: str
    start: dt.datetime
    end: dt.datetime
    usd: float
    #: US$ by line: gpu, system, disk, ipv4, eks.
    lines: dict[str, float]
    #: GPU machine-hours inside the window, by capacity type.
    gpu_hours: dict[str, float]


def billed(
    nodes: Sequence[NodeSpan],
    prices: Prices,
    *,
    configuration: str,
    start: dt.datetime,
    end: dt.datetime,
) -> Cost:
    """The window's cost for `configuration` from the nodes that were up during it."""
    cluster = configuration in CLUSTER_CONFIGURATIONS
    if not cluster and configuration != "A":
        raise ValueError(f"configuration {configuration!r} is not A, B, C or D")
    lines = {"gpu": 0.0, "system": 0.0, "disk": 0.0, "ipv4": 0.0, "eks": 0.0}
    gpu_hours: dict[str, float] = {}
    for node in nodes:
        if node.pool not in (GPU_POOL, SYSTEM_POOL):
            continue  # nothing else runs in a measured session; a CPU mock pool is not priced
        if node.pool == SYSTEM_POOL and not cluster:
            continue
        hours = node.seconds_in(start, end) / 3600
        if hours == 0:
            continue
        rate = prices.hourly(node, max(node.up_from, start))
        lines["gpu" if node.pool == GPU_POOL else "system"] += rate * hours
        lines["disk"] += ROOT_GIB[node.pool] * prices.gp3_per_gib_month / 730 * hours
        lines["ipv4"] += prices.ipv4_per_hour * hours
        if node.pool == GPU_POOL:
            gpu_hours[node.capacity] = gpu_hours.get(node.capacity, 0.0) + hours
    if cluster:
        lines["eks"] = prices.eks_per_hour * (end - start).total_seconds() / 3600
    return Cost(
        configuration=configuration,
        start=start,
        end=end,
        usd=sum(lines.values()),
        lines={k: round(v, 6) for k, v in lines.items()},
        gpu_hours={k: round(v, 6) for k, v in gpu_hours.items()},
    )


# --- The price file, read from AWS on the run day --------------------------------------------

#: Read from the AWS pricing pages on 2026-11-07 (PLAN.md section 7) and 2026-12-19; the
#: Price List API carries EC2 instances, and these three are written down with their source.
EKS_PER_HOUR = 0.10
IPV4_PER_HOUR = 0.005
GP3_PER_GIB_MONTH = 0.08
_LOCATION = {"us-east-1": "US East (N. Virginia)", "ca-central-1": "Canada (Central)"}


def _on_demand(pricing: PricingClient, region: str, instance_type: str) -> float:
    filters: list[Any] = [
        {"Type": "TERM_MATCH", "Field": k, "Value": v}
        for k, v in {
            "instanceType": instance_type,
            "location": _LOCATION[region],
            "operatingSystem": "Linux",
            "tenancy": "Shared",
            "preInstalledSw": "NA",
            "capacitystatus": "Used",
        }.items()
    ]
    got = pricing.get_products(ServiceCode="AmazonEC2", Filters=filters, MaxResults=10)
    for raw in got["PriceList"]:
        product = json.loads(raw)
        for term in product["terms"]["OnDemand"].values():
            for dim in term["priceDimensions"].values():
                usd = float(dim["pricePerUnit"]["USD"])
                if usd > 0:
                    return usd
    raise MissingPrice(f"the Price List API has no on-demand price for {instance_type}")


def read_prices(
    pricing: PricingClient, ec2: EC2Client, *, region: str, since: dt.datetime, today: dt.date
) -> Prices:
    """On-demand list prices now, and the spot history from `since` (with the point in force
    at `since`, which EC2 returns as the first point at or before the start)."""
    on_demand = {t: _on_demand(pricing, region, t) for t in PRICED_TYPES}
    spot: list[SpotPoint] = []
    pages = ec2.get_paginator("describe_spot_price_history").paginate(
        InstanceTypes=list(SPOT_TYPES),  # type: ignore[arg-type]
        ProductDescriptions=["Linux/UNIX"],
        StartTime=since,
        EndTime=dt.datetime.now(dt.UTC),
    )
    for page in pages:
        for p in page["SpotPriceHistory"]:
            spot.append(
                SpotPoint(
                    instance_type=p["InstanceType"],
                    zone=p["AvailabilityZone"],
                    at=p["Timestamp"],
                    usd_per_hour=float(p["SpotPrice"]),
                )
            )
    return Prices(
        read_on=today,
        region=region,
        on_demand=on_demand,
        spot=tuple(sorted(spot, key=lambda p: (p.instance_type, p.zone, p.at))),
        eks_per_hour=EKS_PER_HOUR,
        ipv4_per_hour=IPV4_PER_HOUR,
        gp3_per_gib_month=GP3_PER_GIB_MONTH,
        sources={
            "on_demand": f"AWS Price List API, read {today.isoformat()}",
            "spot": "EC2 DescribeSpotPriceHistory, Linux/UNIX",
            "eks": "aws.amazon.com/eks/pricing, standard support, read 2026-11-07",
            "ipv4": "aws.amazon.com/vpc/pricing, public IPv4, read 2026-12-19",
            "gp3": "aws.amazon.com/ebs/pricing, us-east-1, read 2026-12-19",
        },
    )
