"""The scaler simulation behaves as the fitted mock and the HPA's rules say it should."""

from __future__ import annotations

from itertools import pairwise

import numpy as np
import pytest

from ballast.tune.sim import Scaler, Server, simulate

SERVER = Server(startup_s=60.0)
NEVER = Scaler(running_threshold=1e9, waiting_threshold=1e9)


def _poisson(rate_per_s: float, duration_s: float, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    gaps = rng.exponential(1 / rate_per_s, int(rate_per_s * duration_s * 2))
    t = np.cumsum(gaps)
    return t[t < duration_s]


def _moves(events: tuple[tuple[float, int], ...], up: bool) -> list[float]:
    return [b[0] for a, b in pairwise(events) if (b[1] > a[1]) == up and b[1] != a[1]]


def test_one_request_alone_takes_prefill_plus_its_tokens() -> None:
    r = simulate(np.array([1.0]), SERVER, NEVER, duration_s=30)
    expected = SERVER.prefill_s + SERVER.output_tokens * SERVER.decode_ms / 1000
    assert r.latency_s[0] == pytest.approx(expected, abs=0.25)
    assert r.failed == 0


def test_a_fuller_batch_is_slower() -> None:
    light = simulate(_poisson(0.2, 600), SERVER, NEVER, duration_s=600)
    heavy = simulate(_poisson(2.0, 600), SERVER, NEVER, duration_s=600)
    assert heavy.p(50) > light.p(50) * 1.15


def test_overload_fails_requests_and_none_is_dropped() -> None:
    arrivals = _poisson(12.0, 300)
    r = simulate(arrivals, SERVER, NEVER, duration_s=300)
    assert r.latency_s.shape[0] == arrivals.shape[0]
    assert r.failed > 0
    assert np.isinf(r.p(99))


def test_load_adds_replicas_after_the_threshold_and_pays_for_startup() -> None:
    scaler = Scaler(running_threshold=8, scale_down_stabilization_s=600)
    r = simulate(_poisson(3.0, 900), SERVER, scaler, duration_s=900)
    assert r.max_replicas_seen == 3
    first_up = next(t for t, c in r.scale_events if c > 1)
    assert first_up < 120
    # Three replicas for most of 900 s cost more than one replica would.
    assert r.replica_seconds > 2 * 900


def test_scale_up_is_limited_per_period() -> None:
    scaler = Scaler(running_threshold=1, scale_up_pods=1, scale_up_period_s=60)
    r = simulate(_poisson(3.0, 300), SERVER, scaler, duration_s=300)
    ups = _moves(r.scale_events, up=True)
    assert all(b - a >= 60 for a, b in pairwise(ups))


def test_scale_down_waits_for_the_stabilization_window() -> None:
    # A burst, then silence: the extra replicas stay for the window, then go one at a time.
    burst = _poisson(4.0, 200)
    scaler = Scaler(running_threshold=4, scale_down_stabilization_s=300)
    r = simulate(burst, SERVER, scaler, duration_s=1200)
    downs = _moves(r.scale_events, up=False)
    assert downs
    assert min(downs) >= 200 + 300 - 30


def test_the_same_seed_gives_the_same_run() -> None:
    a = simulate(_poisson(2.0, 300), SERVER, Scaler(running_threshold=8), duration_s=300, seed=3)
    b = simulate(_poisson(2.0, 300), SERVER, Scaler(running_threshold=8), duration_s=300, seed=3)
    assert np.array_equal(a.latency_s, b.latency_s)
    assert a.scale_events == b.scale_events
