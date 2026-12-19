"""The cost test (PLAN.md section 4): a known ledger and a known price file give a known cost,
and a machine without a price stops the computation rather than costing zero."""

from __future__ import annotations

import datetime as dt

import pytest

from ballast import cost

T0 = dt.datetime(2026, 12, 19, 18, 0, tzinfo=dt.UTC)


def at(minutes: float) -> str:
    return (T0 + dt.timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def node(
    name: str,
    created: float,
    *,
    pool: str = "serve-gpu",
    capacity: str = "spot",
    itype: str = "g6.xlarge",
) -> dict[str, object]:
    return {
        "name": name,
        "created": at(created),
        "type": itype,
        "capacity": capacity,
        "zone": "us-east-1a",
        "pool": pool,
        "provider": "aws:///us-east-1a/i-x",
    }


PRICES = cost.Prices(
    read_on=dt.date(2026, 12, 19),
    region="us-east-1",
    on_demand={"g6.xlarge": 0.8048, "t3.large": 0.0832},
    spot=(
        cost.SpotPoint(
            instance_type="g6.xlarge",
            zone="us-east-1a",
            at=T0 - dt.timedelta(days=1),
            usd_per_hour=0.40,
        ),
        cost.SpotPoint(
            instance_type="g6.xlarge",
            zone="us-east-1a",
            at=T0 + dt.timedelta(minutes=30),
            usd_per_hour=0.50,
        ),
    ),
    eks_per_hour=0.10,
    ipv4_per_hour=0.005,
    gp3_per_gib_month=0.01 * 730 / 100,  # 0.01 an hour for a 100 GiB disk
    sources={},
)

# Two system nodes all hour; an on-demand GPU node from before the window to its end; a spot
# node that came at minute 30 and was last seen at minute 45.
LEDGER = [
    {
        "t": at(m),
        "nodes": [
            node("sys1", -60, pool="system", capacity="ON_DEMAND", itype="t3.large"),
            node("sys2", -60, pool="system", capacity="ON_DEMAND", itype="t3.large"),
            node("od", -20, capacity="on-demand"),
        ]
        + ([node("sp", 30)] if 30 <= m <= 45 else []),
        "pods": [],
    }
    for m in range(-5, 66, 5)
]


def test_a_known_cluster_window_costs_what_it_should() -> None:
    c = cost.billed(
        cost.spans(LEDGER), PRICES, configuration="C", start=T0, end=T0 + dt.timedelta(hours=1)
    )
    assert c.lines["gpu"] == pytest.approx(0.8048 + 0.50 * 0.25)
    assert c.lines["system"] == pytest.approx(2 * 0.0832)
    assert c.lines["eks"] == pytest.approx(0.10)
    assert c.lines["ipv4"] == pytest.approx(0.005 * (3 + 0.25))
    assert c.lines["disk"] == pytest.approx(0.01 * 1.25 + 2 * 0.002)
    assert c.gpu_hours == {"on-demand": pytest.approx(1.0), "spot": pytest.approx(0.25)}
    assert c.usd == pytest.approx(sum(c.lines.values()))


def test_a_machine_left_on_pays_for_itself_alone() -> None:
    nodes = [n for n in cost.spans(LEDGER) if n.name in ("sys1", "sys2", "od")]
    c = cost.billed(nodes, PRICES, configuration="A", start=T0, end=T0 + dt.timedelta(hours=1))
    assert c.lines["system"] == 0 and c.lines["eks"] == 0
    assert c.usd == pytest.approx(0.8048 + 0.005 + 0.01)


def test_the_spot_price_is_the_one_in_force() -> None:
    assert PRICES.spot_at("g6.xlarge", "us-east-1a", T0) == 0.40
    assert PRICES.spot_at("g6.xlarge", "us-east-1a", T0 + dt.timedelta(minutes=31)) == 0.50


def test_a_machine_without_a_price_stops_the_report() -> None:
    ledger = [{"t": at(10), "nodes": [node("big", 0, capacity="on-demand", itype="g6.2xlarge")]}]
    with pytest.raises(cost.MissingPrice):
        cost.billed(
            cost.spans(ledger), PRICES, configuration="C", start=T0, end=T0 + dt.timedelta(hours=1)
        )
    ledger = [{"t": at(10), "nodes": [node("sp", 0, itype="g6.2xlarge")]}]
    with pytest.raises(cost.MissingPrice):
        cost.billed(
            cost.spans(ledger), PRICES, configuration="C", start=T0, end=T0 + dt.timedelta(hours=1)
        )


def test_a_node_with_no_capacity_type_is_refused() -> None:
    bad = node("x", 0)
    bad["capacity"] = None
    with pytest.raises(cost.MissingPrice, match="capacity"):
        cost.spans([{"t": at(10), "nodes": [bad]}])
