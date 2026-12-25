"""No cluster outlives its session: the lock, the budget refusal, the teardown check, the reaper.

Leaving three GPU nodes up for a week on demand would cost about three times the project's cap
(PLAN.md section 7), so the rule is code, not a habit (CLAUDE.md):

- `open_session` refuses while another session's lock is live, and refuses when the project's
  spend to date tagged `project=ballast` plus this session's estimate would pass the cap. Otherwise it
  writes a lock with an expiry (six hours by default) to S3, where the hourly watchdog in
  GitHub Actions can read it.
- `check` lists what is left. **Hourly** resources (instances, EKS clusters, EBS volumes,
  Elastic IPs, NAT gateways, load balancers) must be zero after every session. **Kept**
  resources (the weight and results buckets, EBS snapshots, ECR repositories, machine images)
  hold the cache arms between sessions on purpose and are listed with their state; they must
  be zero only at the end of the project (`final=True`).
  **Residue** is what costs nothing but stops the next `terraform destroy`: the project's VPCs
  and the network interfaces left in them (a leftover interface held a subnet for 20 minutes
  and failed the destroy on 2026-11-28). Listed after every session, zero only at the end.
  An interface with a public IPv4 address bills by the hour, so it is hourly, not residue.
- A resource counts as the project's if it carries `project=ballast`, or if it belongs to a
  cluster named `ballast*` by Kubernetes' or Karpenter's own tags: a node Karpenter launched or
  a volume the EBS driver made is still billed if a tag was forgotten.
- `close_session` runs the check after `terraform destroy` and removes the lock only when the
  hourly list is empty. A failed check leaves the lock, so the watchdog reaps on expiry.
- `watchdog` is the hourly job: if there is no live lock and anything hourly is left, it reaps
  it directly through the AWS APIs (a backstop for when `terraform destroy` itself failed).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

import boto3
from botocore.exceptions import ClientError
from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from mypy_boto3_ce import CostExplorerClient
    from mypy_boto3_ec2 import EC2Client
    from mypy_boto3_ec2.type_defs import FilterTypeDef, TagTypeDef
    from mypy_boto3_eks import EKSClient
    from mypy_boto3_elbv2 import ElasticLoadBalancingv2Client
    from mypy_boto3_iam import IAMClient
    from mypy_boto3_s3 import S3Client

TAG_KEY = "project"
TAG_VALUE = "ballast"
CLUSTER_PREFIX = "ballast"
# The role Karpenter's nodes run as (deploy/terraform/session/main.tf, node_iam_role_name).
NODE_ROLE = "ballast-karpenter-node"
#: PLAN.md section 7: hard cap CA$189, at 1.35 CAD/USD (raised from US$111 on 2026-12-19).
CAP_USD = 140.0
#: The cap is for the whole project, so spend is counted from its first month, not this one.
PROJECT_START = dt.date(2026, 11, 1)
LOCK_HOURS = 6.0
LOCK_KEY = "session/lock.json"
#: us-east-1 first since the 2026-11-19 amendment (PLAN.md 2.7); buckets are listed from it.
REGIONS = ("us-east-1", "ca-central-1")

Kind = Literal["hourly", "kept", "residue"]


class SessionRefused(RuntimeError):
    """`session open` will not start: a session is live, or the budget would be passed."""


class TeardownFailed(RuntimeError):
    """Something hourly is still running after a session closed."""


# --- The lock ---------------------------------------------------------------------------


class Lock(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_id: str
    opened_at: dt.datetime
    expires_at: dt.datetime
    estimate_usd: float
    purpose: str

    def live(self, now: dt.datetime) -> bool:
        return now < self.expires_at


class LockStore(Protocol):
    def get(self) -> Lock | None: ...
    def put(self, lock: Lock) -> None: ...
    def delete(self) -> None: ...


@dataclass
class S3LockStore:
    """The lock as one JSON object in the state bucket, readable by the watchdog."""

    bucket: str
    client: S3Client
    key: str = LOCK_KEY

    def get(self) -> Lock | None:
        try:
            body = self.client.get_object(Bucket=self.bucket, Key=self.key)["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                return None
            raise
        return Lock.model_validate_json(body)

    def put(self, lock: Lock) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=self.key,
            Body=lock.model_dump_json().encode(),
            ContentType="application/json",
        )

    def delete(self) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=self.key)


# --- The budget -------------------------------------------------------------------------


class SpendSource(Protocol):
    def project_to_date_usd(self, today: dt.date) -> float: ...


@dataclass
class CostExplorerSpend:
    """Unblended cost tagged `project=ballast` from PROJECT_START to today, from Cost Explorer.

    Project to date, not month to date: the cap is the project's, and a month-to-date count
    would start again from zero on the first of each month.

    Cost Explorer lags by up to a day, and only sees the tag once it is activated as a cost
    allocation tag (a week-0 step, docs/deploy.md). The lag is why every session's estimate is
    added on top rather than trusted to show up.
    """

    client: CostExplorerClient

    def project_to_date_usd(self, today: dt.date) -> float:
        start = PROJECT_START
        end = today + dt.timedelta(days=1)
        result = self.client.get_cost_and_usage(
            TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
            Granularity="MONTHLY",
            Metrics=["UnblendedCost"],
            Filter={"Tags": {"Key": TAG_KEY, "Values": [TAG_VALUE]}},
        )
        return sum(float(r["Total"]["UnblendedCost"]["Amount"]) for r in result["ResultsByTime"])


# Services a session bills under. The spend report shows, for these alone, the cost the tag did
# not reach (EKS's control plane and public IPv4 addresses are billed without resource tags),
# and never any other service's: the account carries other projects.
PROJECT_SERVICES = (
    "Amazon Elastic Compute Cloud - Compute",
    "EC2 - Other",
    "Amazon Elastic Container Service for Kubernetes",
    "Amazon Virtual Private Cloud",
    "Amazon Simple Storage Service",
    "Amazon EC2 Container Registry (ECR)",
    "AWS Fault Injection Simulator",
    "Amazon Simple Queue Service",
    "AWS Key Management Service",
    "AmazonCloudWatch",
    "AWS Cost Explorer",
)


def spend_report(client: CostExplorerClient, start: dt.date, today: dt.date) -> dict[str, object]:
    """What the project has cost from `start` to today, by month and service, from Cost
    Explorer: the cost tagged `project=ballast`, and, for the services a session uses, the cost
    left untagged (which may belong to other projects, so it is an upper bound on what the tag
    missed). Read-only; Cost Explorer lags by up to a day."""
    period = {"Start": start.isoformat(), "End": (today + dt.timedelta(days=1)).isoformat()}

    def by_service(flt: Mapping[str, object], metric: str) -> dict[str, dict[str, float]]:
        out: dict[str, dict[str, float]] = {}
        token: str | None = None
        while True:
            kw: dict[str, object] = {
                "TimePeriod": period,
                "Granularity": "MONTHLY",
                "Metrics": ["UnblendedCost", "NetUnblendedCost"],
                "GroupBy": [{"Type": "DIMENSION", "Key": "SERVICE"}],
                "Filter": flt,
            }
            if token:
                kw["NextPageToken"] = token
            page = client.get_cost_and_usage(**kw)  # type: ignore[arg-type]
            for r in page["ResultsByTime"]:
                month = r["TimePeriod"]["Start"][:7]
                for g in r.get("Groups", []):
                    usd = float(g["Metrics"][metric]["Amount"])
                    if abs(usd) >= 0.005:
                        out.setdefault(month, {})[g["Keys"][0]] = round(usd, 2)
            token = page.get("NextPageToken")
            if not token:
                return out

    tag = {"Tags": {"Key": TAG_KEY, "Values": [TAG_VALUE]}}
    untagged = {
        "And": [
            {"Tags": {"Key": TAG_KEY, "MatchOptions": ["ABSENT"]}},
            {"Dimensions": {"Key": "SERVICE", "Values": list(PROJECT_SERVICES)}},
        ]
    }

    def total(d: dict[str, dict[str, float]]) -> float:
        return round(sum(v for m in d.values() for v in m.values()), 2)

    # Gross is the usage as priced; net is after credits and discounts, what is paid.
    tagged = by_service(tag, "UnblendedCost")
    loose = by_service(untagged, "UnblendedCost")
    return {
        "from": start.isoformat(),
        "to": today.isoformat(),
        "metric": "UnblendedCost (gross) and NetUnblendedCost (after credits), US$, before tax",
        "tagged": tagged,
        "tagged_total_usd": total(tagged),
        "tagged_net_total_usd": total(by_service(tag, "NetUnblendedCost")),
        "untagged_in_project_services": loose,
        "untagged_total_usd": total(loose),
        "untagged_net_total_usd": total(by_service(untagged, "NetUnblendedCost")),
        "cap_usd": CAP_USD,
    }


def open_session(
    store: LockStore,
    spend: SpendSource,
    *,
    estimate_usd: float,
    purpose: str,
    now: dt.datetime,
    hours: float = LOCK_HOURS,
    cap_usd: float = CAP_USD,
) -> Lock:
    """Write a lock, or refuse. Never overrides a live lock."""
    if estimate_usd <= 0:
        raise ValueError("a session's estimate must be positive; a free session is not one")
    if not 0 < hours <= LOCK_HOURS:
        raise ValueError(f"a lock lasts at most {LOCK_HOURS} hours")
    current = store.get()
    if current is not None and current.live(now):
        raise SessionRefused(
            f"session {current.session_id} is open until {current.expires_at.isoformat()}"
        )
    spent = spend.project_to_date_usd(now.date())
    if spent + estimate_usd > cap_usd:
        raise SessionRefused(
            f"project-to-date tagged spend US${spent:.2f} plus this session's US${estimate_usd:.2f} "
            f"would pass the cap of US${cap_usd:.2f} (PLAN.md section 7)"
        )
    lock = Lock(
        session_id=uuid.uuid4().hex[:12],
        opened_at=now,
        expires_at=now + dt.timedelta(hours=hours),
        estimate_usd=estimate_usd,
        purpose=purpose,
    )
    store.put(lock)
    return lock


# --- The teardown check -----------------------------------------------------------------


@dataclass(frozen=True)
class Leftover:
    kind: Kind
    service: str
    region: str
    id: str
    detail: str = ""


def _tags(tags: Iterable[TagTypeDef] | None) -> dict[str, str]:
    return {t["Key"]: t["Value"] for t in (tags or []) if "Key" in t and "Value" in t}


def ours(tags: dict[str, str]) -> bool:
    """The project's by its own tag, or by the tags Kubernetes and Karpenter put on what they
    create for a cluster named ballast*."""
    if tags.get(TAG_KEY) == TAG_VALUE:
        return True
    for key, value in tags.items():
        if key.startswith("kubernetes.io/cluster/") and key.split("/", 2)[2].startswith(
            CLUSTER_PREFIX
        ):
            return True
        if key in {"eks:cluster-name", "karpenter.k8s.aws/cluster"} and value.startswith(
            CLUSTER_PREFIX
        ):
            return True
    return False


@dataclass
class Clients:
    ec2: EC2Client
    eks: EKSClient
    elbv2: ElasticLoadBalancingv2Client
    s3: S3Client
    region: str


def clients_for(region: str) -> Clients:
    return Clients(
        ec2=boto3.client("ec2", region_name=region),
        eks=boto3.client("eks", region_name=region),
        elbv2=boto3.client("elbv2", region_name=region),
        s3=boto3.client("s3", region_name=region),
        region=region,
    )


def scan(
    c: Clients, *, results_bucket: str | None = None, state_bucket: str | None = None
) -> list[Leftover]:
    """Everything the project has in `c.region`, classed hourly or kept."""
    out: list[Leftover] = []
    r = c.region
    live: Sequence[FilterTypeDef] = [
        {"Name": "instance-state-name", "Values": ["pending", "running", "stopping", "stopped"]}
    ]
    for page in c.ec2.get_paginator("describe_instances").paginate(Filters=live):
        for res in page["Reservations"]:
            for inst in res.get("Instances", []):
                if ours(_tags(inst.get("Tags"))):
                    out.append(
                        Leftover(
                            "hourly",
                            "ec2:instance",
                            r,
                            inst["InstanceId"],
                            inst.get("InstanceType", ""),
                        )
                    )
    for vpage in c.ec2.get_paginator("describe_volumes").paginate():
        for vol in vpage["Volumes"]:
            if ours(_tags(vol.get("Tags"))):
                out.append(
                    Leftover("hourly", "ec2:volume", r, vol["VolumeId"], f"{vol['Size']} GiB")
                )
    for addr in c.ec2.describe_addresses()["Addresses"]:
        if ours(_tags(addr.get("Tags"))):
            out.append(
                Leftover(
                    "hourly", "ec2:eip", r, addr.get("AllocationId", "?"), addr.get("PublicIp", "")
                )
            )
    for nat in c.ec2.describe_nat_gateways()["NatGateways"]:
        if nat.get("State") not in {"deleted", "deleting"} and ours(_tags(nat.get("Tags"))):
            out.append(Leftover("hourly", "ec2:natgateway", r, nat["NatGatewayId"]))
    for name in c.eks.list_clusters()["clusters"]:
        cluster = c.eks.describe_cluster(name=name)["cluster"]
        if name.startswith(CLUSTER_PREFIX) or cluster.get("tags", {}).get(TAG_KEY) == TAG_VALUE:
            out.append(Leftover("hourly", "eks:cluster", r, name))
    lbs = c.elbv2.describe_load_balancers()["LoadBalancers"]
    if lbs:
        arns = [lb["LoadBalancerArn"] for lb in lbs]
        for i in range(0, len(arns), 20):
            for desc in c.elbv2.describe_tags(ResourceArns=arns[i : i + 20])["TagDescriptions"]:
                tags = {t["Key"]: t.get("Value", "") for t in desc.get("Tags", [])}
                if ours(tags):
                    out.append(
                        Leftover("hourly", "elb:loadbalancer", r, desc.get("ResourceArn", "?"))
                    )
    for vpc in c.ec2.describe_vpcs()["Vpcs"]:
        if not ours(_tags(vpc.get("Tags"))):
            continue
        out.append(Leftover("residue", "ec2:vpc", r, vpc["VpcId"], vpc.get("CidrBlock", "")))
        in_vpc: Sequence[FilterTypeDef] = [{"Name": "vpc-id", "Values": [vpc["VpcId"]]}]
        for npage in c.ec2.get_paginator("describe_network_interfaces").paginate(Filters=in_vpc):
            for eni in npage["NetworkInterfaces"]:
                public = eni.get("Association", {}).get("PublicIp", "")
                attached = eni.get("Attachment", {}).get("InstanceId", "")
                detail = " ".join(
                    x
                    for x in (
                        eni.get("Status", ""),
                        eni.get("InterfaceType", ""),
                        attached,
                        public,
                        repr(eni.get("Description", "")),
                    )
                    if x
                )
                out.append(
                    Leftover(
                        "hourly" if public else "residue",
                        "ec2:eni",
                        r,
                        eni["NetworkInterfaceId"],
                        detail,
                    )
                )
    for snap in c.ec2.describe_snapshots(OwnerIds=["self"])["Snapshots"]:
        if ours(_tags(snap.get("Tags"))):
            out.append(
                Leftover("kept", "ec2:snapshot", r, snap["SnapshotId"], f"{snap['VolumeSize']} GiB")
            )
    for image in c.ec2.describe_images(Owners=["self"])["Images"]:
        if ours(_tags(image.get("Tags"))):
            out.append(Leftover("kept", "ec2:image", r, image["ImageId"]))
    if r == REGIONS[0]:
        # Buckets are global in the listing; scanned once, from the first region.
        for bucket in c.s3.list_buckets().get("Buckets", []):
            name = bucket.get("Name", "")
            if name in {results_bucket, state_bucket}:
                continue
            try:
                tagset = c.s3.get_bucket_tagging(Bucket=name)["TagSet"]
            except ClientError:
                continue
            if ours({t["Key"]: t["Value"] for t in tagset}):
                out.append(Leftover("kept", "s3:bucket", "global", name))
    return out


@dataclass(frozen=True)
class CheckResult:
    leftovers: tuple[Leftover, ...]
    final: bool

    @property
    def failing(self) -> tuple[Leftover, ...]:
        return tuple(x for x in self.leftovers if x.kind == "hourly" or self.final)

    @property
    def clean(self) -> bool:
        return not self.failing


def check(
    regions: Sequence[Clients],
    *,
    final: bool = False,
    results_bucket: str | None = None,
    state_bucket: str | None = None,
) -> CheckResult:
    found: list[Leftover] = []
    for c in regions:
        found.extend(scan(c, results_bucket=results_bucket, state_bucket=state_bucket))
    return CheckResult(leftovers=tuple(found), final=final)


def close_session(store: LockStore, regions: Sequence[Clients], **kw: str | None) -> CheckResult:
    """After `terraform destroy`: check, and drop the lock only when nothing hourly is left."""
    result = check(
        regions, results_bucket=kw.get("results_bucket"), state_bucket=kw.get("state_bucket")
    )
    if not result.clean:
        listed = ", ".join(f"{x.service} {x.id} ({x.region})" for x in result.failing)
        raise TeardownFailed(
            f"still running after destroy: {listed}. The lock is left in place; the watchdog "
            "reaps on expiry, or run `ballast teardown reap` now"
        )
    store.delete()
    return result


# --- The reaper -------------------------------------------------------------------------


def reap(regions: Sequence[Clients], leftovers: Iterable[Leftover]) -> list[Leftover]:
    """Delete hourly leftovers through the AWS APIs. Kept resources are never touched here."""
    by_region = {c.region: c for c in regions}
    done: list[Leftover] = []
    pending = [x for x in leftovers if x.kind == "hourly"]
    # Clusters first (their node groups and the nodes they own go with them), then instances,
    # then what the instances held: load balancers, NAT gateways, addresses, volumes.
    order = [
        "eks:cluster",
        "ec2:instance",
        "elb:loadbalancer",
        "ec2:natgateway",
        "ec2:eip",
        "ec2:volume",
    ]
    for service in order:
        for x in [p for p in pending if p.service == service]:
            c = by_region[x.region]
            if service == "eks:cluster":
                for ng in c.eks.list_nodegroups(clusterName=x.id).get("nodegroups", []):
                    c.eks.delete_nodegroup(clusterName=x.id, nodegroupName=ng)
                try:
                    c.eks.delete_cluster(name=x.id)
                except ClientError as exc:
                    # Node groups delete asynchronously, so the cluster refuses while they go.
                    # The next run deletes it; this one goes on to terminate the instances,
                    # which are what bill. On 2026-12-25 raising here left a whole cluster up
                    # for three hours after its lock expired.
                    if exc.response.get("Error", {}).get("Code") != "ResourceInUseException":
                        raise
                    continue
            elif service == "ec2:instance":
                c.ec2.terminate_instances(InstanceIds=[x.id])
            elif service == "elb:loadbalancer":
                c.elbv2.delete_load_balancer(LoadBalancerArn=x.id)
            elif service == "ec2:natgateway":
                c.ec2.delete_nat_gateway(NatGatewayId=x.id)
            elif service == "ec2:eip":
                c.ec2.release_address(AllocationId=x.id)
            elif service == "ec2:volume":
                try:
                    c.ec2.delete_volume(VolumeId=x.id)
                except ClientError as exc:
                    # Still attached to an instance that is terminating: the next hourly run
                    # gets it. Reported, not swallowed.
                    if exc.response.get("Error", {}).get("Code") != "VolumeInUse":
                        raise
                    continue
            done.append(x)
    return done


def sweep(regions: Sequence[Clients]) -> list[Leftover]:
    """Delete the idle network interfaces left in the project's VPCs, so `terraform destroy`
    can remove the subnets and security groups they hold. The VPC CNI makes these for the pods
    on a node and can leave one behind when Karpenter terminates the node mid-allocation (one
    did on 2026-11-28). Only interfaces in the `available` state: one still attached belongs to
    a running node and is not ours to take."""
    by_region = {c.region: c for c in regions}
    done: list[Leftover] = []
    for x in check(regions).leftovers:
        if x.service != "ec2:eni" or not x.detail.startswith("available"):
            continue
        try:
            by_region[x.region].ec2.delete_network_interface(NetworkInterfaceId=x.id)
        except ClientError as exc:
            # Attached between the listing and the delete, or already gone: not idle.
            code = exc.response.get("Error", {}).get("Code")
            if code not in {"InvalidNetworkInterfaceID.NotFound", "InvalidNetworkInterface.InUse"}:
                raise
            continue
        done.append(x)
    return done


def sweep_profiles(iam: IAMClient, role: str = NODE_ROLE) -> list[Leftover]:
    """Delete the instance profiles Karpenter made for the node role and left behind, so
    `terraform destroy` can delete the role. Karpenter creates one per EC2NodeClass under
    the path /karpenter/ and deletes it with the node class; a node class whose deletion
    waits on a NodeClaim that never launched outlives Karpenter's uninstall and keeps its
    profile (2026-12-06: destroy failed on the role). Profiles outside /karpenter/ are
    Terraform's and are left to it. They cost nothing; this only unblocks the destroy."""
    done: list[Leftover] = []
    try:
        profiles = iam.list_instance_profiles_for_role(RoleName=role)["InstanceProfiles"]
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "NoSuchEntity":
            return done
        raise
    for p in profiles:
        if not p["Path"].startswith("/karpenter/"):
            continue
        name = p["InstanceProfileName"]
        iam.remove_role_from_instance_profile(InstanceProfileName=name, RoleName=role)
        iam.delete_instance_profile(InstanceProfileName=name)
        done.append(Leftover("residue", "iam:instance-profile", "global", name, p["Path"]))
    return done


@dataclass(frozen=True)
class WatchdogResult:
    lock: Lock | None
    reaped: tuple[Leftover, ...]
    skipped_live_lock: bool


def watchdog(store: LockStore, regions: Sequence[Clients], *, now: dt.datetime) -> WatchdogResult:
    """The hourly job: reap everything hourly unless a live lock says a session is running."""
    lock = store.get()
    if lock is not None and lock.live(now):
        return WatchdogResult(lock=lock, reaped=(), skipped_live_lock=True)
    leftovers = check(regions).leftovers
    reaped = reap(regions, leftovers) + sweep(regions)
    if lock is not None and not check(regions).failing:
        store.delete()
    return WatchdogResult(lock=lock, reaped=tuple(reaped), skipped_live_lock=False)


def describe(result: CheckResult) -> str:
    lines = [
        f"{x.kind:6} {x.service:18} {x.region:13} {x.id} {x.detail}".rstrip()
        for x in result.leftovers
    ]
    verdict = "clean" if result.clean else f"FAILED: {len(result.failing)} left that must not be"
    return json.dumps({"verdict": verdict, "leftovers": lines}, indent=2)
