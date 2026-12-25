"""The session rules, against moto: a resource left behind fails the check, an expired lock
gets reaped, and the budget refuses a session that would pass the cap."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from moto import mock_aws

from ballast import session as s

if TYPE_CHECKING:
    from mypy_boto3_ce import CostExplorerClient

NOW = dt.datetime(2026, 11, 20, 14, 0, tzinfo=dt.UTC)
STATE = "ballast-state-test"
OURS = [{"Key": "project", "Value": "ballast"}]


@pytest.fixture
def aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[s.Clients]]:
    for k, v in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_DEFAULT_REGION": "ca-central-1",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        regions = [s.clients_for(r) for r in s.REGIONS]
        _bucket(regions[0], STATE)
        yield regions


def _bucket(c: s.Clients, name: str) -> None:
    """us-east-1 refuses an explicit location constraint; every other region needs one."""
    if c.region == "us-east-1":
        c.s3.create_bucket(Bucket=name)
    else:
        c.s3.create_bucket(
            Bucket=name, CreateBucketConfiguration={"LocationConstraint": cast(Any, c.region)}
        )


def store(regions: list[s.Clients]) -> s.S3LockStore:
    return s.S3LockStore(bucket=STATE, client=regions[0].s3)


class Spent:
    def __init__(self, usd: float) -> None:
        self.usd = usd

    def project_to_date_usd(self, today: dt.date) -> float:
        return self.usd


def _ami(c: s.Clients) -> str:
    return c.ec2.describe_images(Owners=["amazon"])["Images"][0]["ImageId"]


def _instance(c: s.Clients, tags: list[dict[str, str]]) -> str:
    out = c.ec2.run_instances(
        ImageId=_ami(c),
        MinCount=1,
        MaxCount=1,
        InstanceType="g6.xlarge",
        TagSpecifications=[{"ResourceType": "instance", "Tags": cast(Any, tags)}],
    )
    return out["Instances"][0]["InstanceId"]


# --- open -------------------------------------------------------------------------------


def test_open_writes_a_lock_that_expires(aws: list[s.Clients]) -> None:
    lock = s.open_session(store(aws), Spent(10), estimate_usd=8, purpose="coldstart", now=NOW)
    assert lock.expires_at == NOW + dt.timedelta(hours=6)
    assert store(aws).get() == lock


def test_open_refuses_while_a_session_is_live(aws: list[s.Clients]) -> None:
    s.open_session(store(aws), Spent(0), estimate_usd=8, purpose="a", now=NOW)
    with pytest.raises(s.SessionRefused, match="is open until"):
        s.open_session(
            store(aws), Spent(0), estimate_usd=8, purpose="b", now=NOW + dt.timedelta(hours=1)
        )
    # Once the first lock has expired, a new session may open.
    s.open_session(
        store(aws), Spent(0), estimate_usd=8, purpose="c", now=NOW + dt.timedelta(hours=7)
    )


def test_open_refuses_past_the_cap(aws: list[s.Clients]) -> None:
    with pytest.raises(s.SessionRefused, match="would pass the cap"):
        s.open_session(store(aws), Spent(135), estimate_usd=8, purpose="x", now=NOW)
    assert store(aws).get() is None
    s.open_session(store(aws), Spent(130), estimate_usd=8, purpose="x", now=NOW)


def test_open_refuses_a_free_or_endless_session(aws: list[s.Clients]) -> None:
    with pytest.raises(ValueError):
        s.open_session(store(aws), Spent(0), estimate_usd=0, purpose="x", now=NOW)
    with pytest.raises(ValueError):
        s.open_session(store(aws), Spent(0), estimate_usd=5, purpose="x", now=NOW, hours=24)


def test_cost_explorer_spend_is_the_tagged_project_to_date() -> None:
    seen: dict[str, Any] = {}

    def get_cost_and_usage(**kw: Any) -> dict[str, Any]:
        seen.update(kw)
        return {
            "ResultsByTime": [
                {"Total": {"UnblendedCost": {"Amount": amount}}}
                for amount in ("0.25", "49.75", "41.25")
            ]
        }

    client = cast("CostExplorerClient", SimpleNamespace(get_cost_and_usage=get_cost_and_usage))
    # In January the count still starts at the project's first month: a month-to-date count
    # would forget November and December and let the cap be passed.
    assert s.CostExplorerSpend(client).project_to_date_usd(dt.date(2027, 1, 20)) == 91.25
    assert seen["Filter"] == {"Tags": {"Key": "project", "Values": ["ballast"]}}
    assert seen["TimePeriod"] == {"Start": "2026-11-01", "End": "2027-01-21"}


def test_spend_report_sums_the_tag_and_shows_only_project_services_untagged() -> None:
    calls: list[dict[str, Any]] = []

    def get_cost_and_usage(**kw: Any) -> dict[str, Any]:
        calls.append(kw)

        def g(service: str, usd: str) -> dict[str, Any]:
            net = str(float(usd) - 1)  # a dollar of credit on every line
            m = {"UnblendedCost": {"Amount": usd}, "NetUnblendedCost": {"Amount": net}}
            return {"Keys": [service], "Metrics": m}

        if "Tags" in kw["Filter"]:
            if "NextPageToken" not in kw:  # two pages: the second must be read too
                nov = {
                    "TimePeriod": {"Start": "2026-11-01"},
                    "Groups": [g("EC2 - Other", "10.004")],
                }
                return {"ResultsByTime": [nov], "NextPageToken": "p2"}
            dec = {
                "TimePeriod": {"Start": "2026-12-01"},
                "Groups": [g("EC2 - Other", "5.50"), g("Tax", "0.001")],
            }
            return {"ResultsByTime": [dec]}
        dec = {
            "TimePeriod": {"Start": "2026-12-01"},
            "Groups": [g("Amazon Virtual Private Cloud", "2.25")],
        }
        return {"ResultsByTime": [dec]}

    client = cast("CostExplorerClient", SimpleNamespace(get_cost_and_usage=get_cost_and_usage))
    r = s.spend_report(client, dt.date(2026, 11, 1), dt.date(2026, 12, 19))
    assert r["tagged"] == {"2026-11": {"EC2 - Other": 10.0}, "2026-12": {"EC2 - Other": 5.5}}
    assert r["tagged_total_usd"] == 15.5
    assert r["tagged_net_total_usd"] == 12.5  # 9.0 + 4.5 - 0.999: a credit line is kept
    assert r["untagged_total_usd"] == 2.25
    assert calls[0]["TimePeriod"] == {"Start": "2026-11-01", "End": "2026-12-20"}
    untagged = [c for c in calls if "And" in c["Filter"]]
    [services] = [
        f["Dimensions"]["Values"] for f in untagged[0]["Filter"]["And"] if "Dimensions" in f
    ]
    assert set(services) == set(s.PROJECT_SERVICES)  # never the whole account


# --- check ------------------------------------------------------------------------------


def test_clean_account_passes(aws: list[s.Clients]) -> None:
    assert s.check(aws, state_bucket=STATE).clean


def test_a_tagged_instance_left_behind_fails(aws: list[s.Clients]) -> None:
    iid = _instance(aws[1], OURS)
    result = s.check(aws, state_bucket=STATE)
    assert not result.clean
    assert [(x.service, x.id, x.region) for x in result.failing] == [
        ("ec2:instance", iid, aws[1].region)
    ]


def test_a_karpenter_node_without_the_project_tag_still_fails(aws: list[s.Clients]) -> None:
    _instance(aws[0], [{"Key": "karpenter.k8s.aws/cluster", "Value": "ballast-s3"}])
    assert not s.check(aws, state_bucket=STATE).clean


def test_someone_elses_instance_is_ignored(aws: list[s.Clients]) -> None:
    _instance(aws[0], [{"Key": "project", "Value": "realtime-risk"}])
    assert s.check(aws, state_bucket=STATE).clean


def test_volumes_and_addresses_are_hourly(aws: list[s.Clients]) -> None:
    c = aws[0]
    c.ec2.create_volume(
        AvailabilityZone=f"{c.region}a",
        Size=100,
        TagSpecifications=[{"ResourceType": "volume", "Tags": cast(Any, OURS)}],
    )
    c.ec2.allocate_address(
        Domain="vpc", TagSpecifications=[{"ResourceType": "elastic-ip", "Tags": cast(Any, OURS)}]
    )
    services = sorted(x.service for x in s.check(aws, state_bucket=STATE).failing)
    assert services == ["ec2:eip", "ec2:volume"]


def test_kept_caches_pass_a_session_check_and_fail_the_final_one(aws: list[s.Clients]) -> None:
    c = aws[0]
    vol = c.ec2.create_volume(AvailabilityZone=f"{c.region}a", Size=20)
    c.ec2.create_snapshot(
        VolumeId=vol["VolumeId"],
        TagSpecifications=[{"ResourceType": "snapshot", "Tags": cast(Any, OURS)}],
    )
    c.ec2.delete_volume(VolumeId=vol["VolumeId"])
    _bucket(c, "ballast-weights-test")
    c.s3.put_bucket_tagging(Bucket="ballast-weights-test", Tagging={"TagSet": cast(Any, OURS)})
    session = s.check(aws, state_bucket=STATE)
    assert session.clean
    assert sorted(x.service for x in session.leftovers) == ["ec2:snapshot", "s3:bucket"]
    assert not s.check(aws, final=True, state_bucket=STATE).clean


def test_a_left_interface_in_a_project_vpc_is_residue(aws: list[s.Clients]) -> None:
    # The 2026-11-28 close: a network interface held a subnet and failed the destroy. It costs
    # nothing, so the session check passes, lists it, and the final check refuses it.
    c = aws[0]
    vpc = c.ec2.create_vpc(
        CidrBlock="10.42.0.0/16",
        TagSpecifications=[{"ResourceType": "vpc", "Tags": cast(Any, OURS)}],
    )["Vpc"]["VpcId"]
    subnet = c.ec2.create_subnet(VpcId=vpc, CidrBlock="10.42.0.0/20")["Subnet"]["SubnetId"]
    c.ec2.create_network_interface(SubnetId=subnet, Description="aws-K8S-i-0abc")
    other = c.ec2.create_vpc(CidrBlock="10.9.0.0/16")["Vpc"]["VpcId"]
    c.ec2.create_network_interface(
        SubnetId=c.ec2.create_subnet(VpcId=other, CidrBlock="10.9.0.0/20")["Subnet"]["SubnetId"]
    )
    session = s.check(aws, state_bucket=STATE)
    assert session.clean
    found = sorted((x.kind, x.service) for x in session.leftovers)
    assert found == [("residue", "ec2:eni"), ("residue", "ec2:vpc")]
    assert "aws-K8S-i-0abc" in next(x.detail for x in session.leftovers if x.service == "ec2:eni")
    assert not s.check(aws, final=True, state_bucket=STATE).clean
    swept = s.sweep(aws)
    assert [x.service for x in swept] == ["ec2:eni"]
    assert [x.service for x in s.check(aws, state_bucket=STATE).leftovers] == ["ec2:vpc"]
    # Someone else's interface, in someone else's VPC, is still there.
    assert len(c.ec2.describe_network_interfaces()["NetworkInterfaces"]) == 1


def test_sweep_frees_the_node_role_from_a_profile_karpenter_left(aws: list[s.Clients]) -> None:
    # The 2026-12-06 close: a node class outlived Karpenter, its instance profile kept the node
    # role, and destroy could not delete the role. Only Karpenter's own profiles go.
    import boto3

    iam = boto3.client("iam")
    iam.create_role(RoleName=s.NODE_ROLE, AssumeRolePolicyDocument="{}")
    for name, path in [("ballast_123", "/karpenter/us-east-1/ballast/abc/"), ("tf-own", "/")]:
        iam.create_instance_profile(InstanceProfileName=name, Path=path)
        iam.add_role_to_instance_profile(InstanceProfileName=name, RoleName=s.NODE_ROLE)
    swept = s.sweep_profiles(iam)
    assert [(x.service, x.id) for x in swept] == [("iam:instance-profile", "ballast_123")]
    left = iam.list_instance_profiles_for_role(RoleName=s.NODE_ROLE)["InstanceProfiles"]
    assert [p["InstanceProfileName"] for p in left] == ["tf-own"]
    assert s.sweep_profiles(iam) == []
    assert s.sweep_profiles(iam, role="ballast-absent") == []


# --- close, reap, watchdog --------------------------------------------------------------


def test_close_keeps_the_lock_when_something_is_left(aws: list[s.Clients]) -> None:
    st = store(aws)
    s.open_session(st, Spent(0), estimate_usd=8, purpose="x", now=NOW)
    _instance(aws[0], OURS)
    with pytest.raises(s.TeardownFailed, match="lock is left in place"):
        s.close_session(st, aws, state_bucket=STATE)
    assert st.get() is not None


def test_close_drops_the_lock_when_clean(aws: list[s.Clients]) -> None:
    st = store(aws)
    s.open_session(st, Spent(0), estimate_usd=8, purpose="x", now=NOW)
    s.close_session(st, aws, state_bucket=STATE)
    assert st.get() is None


def test_watchdog_leaves_a_live_session_alone(aws: list[s.Clients]) -> None:
    st = store(aws)
    s.open_session(st, Spent(0), estimate_usd=8, purpose="x", now=NOW)
    _instance(aws[0], OURS)
    result = s.watchdog(st, aws, now=NOW + dt.timedelta(hours=2))
    assert result.skipped_live_lock
    assert not s.check(aws).clean


def test_watchdog_reaps_after_the_lock_expires(aws: list[s.Clients]) -> None:
    st = store(aws)
    s.open_session(st, Spent(0), estimate_usd=8, purpose="x", now=NOW)
    iid = _instance(aws[0], OURS)
    _instance(aws[1], [{"Key": "project", "Value": "realtime-risk"}])
    result = s.watchdog(st, aws, now=NOW + dt.timedelta(hours=6, minutes=1))
    assert [x.id for x in result.reaped] == [iid]
    assert s.check(aws, state_bucket=STATE).clean
    assert st.get() is None
    # Someone else's instance is still running.
    running = aws[1].ec2.describe_instances(
        Filters=[{"Name": "instance-state-name", "Values": ["running"]}]
    )["Reservations"]
    assert len(running) == 1


def test_reap_terminates_instances_while_the_cluster_still_refuses(
    aws: list[s.Clients], monkeypatch: pytest.MonkeyPatch
) -> None:
    from botocore.exceptions import ClientError

    def refuse(**_: Any) -> None:
        err = {"Error": {"Code": "ResourceInUseException", "Message": "node groups attached"}}
        raise ClientError(cast(Any, err), "DeleteCluster")

    c = aws[0]
    monkeypatch.setattr(c.eks, "list_nodegroups", lambda **_: {"nodegroups": []})
    monkeypatch.setattr(c.eks, "delete_cluster", refuse)
    iid = _instance(c, OURS)
    leftovers = [
        s.Leftover("hourly", "eks:cluster", c.region, "ballast"),
        s.Leftover("hourly", "ec2:instance", c.region, iid),
    ]
    done = s.reap(aws, leftovers)
    assert [x.id for x in done] == [iid]
    state = c.ec2.describe_instances(InstanceIds=[iid])["Reservations"][0]["Instances"][0]
    assert state["State"]["Name"] in {"shutting-down", "terminated"}


def test_watchdog_reaps_with_no_lock_at_all(aws: list[s.Clients]) -> None:
    _instance(aws[0], OURS)
    result = s.watchdog(store(aws), aws, now=NOW)
    assert len(result.reaped) == 1
    assert s.check(aws, state_bucket=STATE).clean
