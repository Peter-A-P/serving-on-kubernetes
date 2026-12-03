"""A simulation of configuration C on the fitted mock, for searching the scaler's thresholds.

Each tuning replay on k3d is a real hour (time is never compressed), so the search runs here and
only the chosen thresholds are replayed on k3d (PLAN.md 2.6, amended 2026-12-03). What it
imitates, and only that:

- **A replica** is the fitted mock (docs/mock.md, `values-k3d-l4.yaml`): up to `max_num_seqs`
  requests run at once and the rest wait; a running request spends `prefill_s` before its
  first token, then decodes `output_tokens` tokens, each step taking `decode_ms` plus
  `decode_ms_per_running` for every other request running beside it; each request's token
  count is drawn around `output_tokens` with spread `work_sigma`. A request still running
  `timeout_s` after it was sent has failed, as the replay counts it, and leaves the server.
- **The Service** sends each request to a ready replica at random, as kube-proxy does.
- **Prometheus** scrapes the replicas' running and waiting gauges every `scrape_s`.
- **KEDA and the HPA**, every `sync_s`: each trigger proposes `ceil(total / threshold)`
  replicas, or keeps the count when the per-replica value is within the HPA's 10% tolerance;
  the larger proposal wins, clamped to min and max. Up: at most `scale_up_pods` added per
  `scale_up_period_s`. Down: the highest proposal over `scale_down_stabilization_s`, at most
  `scale_down_pods` removed per `scale_down_period_s`.
- **A new replica** costs from the moment it is asked for and serves after `startup_s` (a node,
  the image, the weights, the load). A replica scaled away takes no new requests, finishes the
  ones it has, and costs until it is empty; the newest goes first, a starting one before a
  ready one.

The defaults are fitted to the first GPU session's two development replays (docs/mock.md): with
them, one L4 under the ramp replay at p 0.1 gives a median of 6.9 s and a p95 of 8.5 s against
the measured 6.2 s and 8.7 s, and 4.97 s and 5.80 s against 4.77 s and 5.71 s at p 0.05. The
median is pessimistic by a tenth and the p95 within a fiftieth, which errs towards more replicas.

It does not imitate prefix caching, chunked prefill, varying answer lengths, Karpenter packing
replicas onto nodes, or a spot reclaim. Time advances in steps of `dt_s`.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray

#: The HPA's default tolerance: no change while the metric is within 10% of its target.
TOLERANCE = 0.1


@dataclass(frozen=True)
class Server:
    max_num_seqs: int = 64
    prefill_s: float = 0.3
    decode_ms: float = 21.5
    decode_ms_per_running: float = 0.3
    output_tokens: int = 210
    #: Spread of a request's work around `output_tokens` (lognormal sigma): answers differ in
    #: length and decode steps in speed. 0.09 puts the unloaded p95 at 1.16 times the median,
    #: as the L4's was (docs/mock.md).
    work_sigma: float = 0.09
    #: How much a prompt being prefilled slows the requests decoding beside it: with k
    #: prefilling, the others decode at 1 / (1 + k * prefill_stall) of their pace, as vLLM's
    #: chunked prefill shares each step between them.
    prefill_stall: float = 1.0
    startup_s: float = 600.0
    timeout_s: float = 120.0


@dataclass(frozen=True)
class Scaler:
    running_threshold: float
    waiting_threshold: float = 4
    min_replicas: int = 1
    max_replicas: int = 3
    scale_up_pods: int = 1
    scale_up_period_s: float = 30
    scale_down_pods: int = 1
    scale_down_period_s: float = 120
    scale_down_stabilization_s: float = 300
    scrape_s: float = 5
    sync_s: float = 15


@dataclass
class _Replica:
    asked_s: float
    ready_s: float
    draining: bool = False
    gone_s: float | None = None
    queue: deque[int] = field(default_factory=deque)
    running: list[int] = field(default_factory=list)
    prefill: list[float] = field(default_factory=list)
    tokens: list[float] = field(default_factory=list)

    def busy(self) -> bool:
        return bool(self.queue or self.running)


@dataclass(frozen=True)
class Result:
    latency_s: NDArray[np.float64]  # send to last token; inf for a failed request
    replica_seconds: float
    max_replicas_seen: int
    scale_events: tuple[tuple[float, int], ...]  # (time, replicas asked for)

    @property
    def failed(self) -> int:
        return int(np.isinf(self.latency_s).sum())

    def p(self, q: float) -> float:
        """The q-th percentile of latency, failures counted as never finishing."""
        return float(np.quantile(self.latency_s, q / 100, method="higher"))


def simulate(
    arrivals_s: NDArray[np.float64],
    server: Server,
    scaler: Scaler,
    *,
    duration_s: float = 3600.0,
    dt_s: float = 0.1,
    seed: int = 0,
) -> Result:
    """Run one window. `arrivals_s` are send times in seconds from the window's start."""
    rng = np.random.Generator(np.random.PCG64(seed))
    order = np.sort(np.asarray(arrivals_s, dtype=np.float64))
    n = order.shape[0]
    latency = np.full(n, np.inf)
    work = np.asarray(rng.lognormal(0.0, server.work_sigma, size=n), dtype=np.float64)
    work *= server.output_tokens
    replicas = [_Replica(asked_s=0.0, ready_s=0.0) for _ in range(scaler.min_replicas)]
    events: list[tuple[float, int]] = [(0.0, scaler.min_replicas)]
    proposals: deque[tuple[float, int]] = deque()
    ups: deque[tuple[float, int]] = deque()
    downs: deque[tuple[float, int]] = deque()
    seen = (0, 0)  # the last scrape: running, waiting
    nxt = 0
    t = 0.0
    steps = math.ceil(duration_s / dt_s)
    scrape_every = max(1, round(scaler.scrape_s / dt_s))
    sync_every = max(1, round(scaler.sync_s / dt_s))
    # The window ends; the requests still in flight run on to their timeout, so the last ones
    # are not dropped (a failed request is an answer that was not correct, never dropped).
    tail = math.ceil(server.timeout_s / dt_s)
    for step in range(steps + tail):
        t = step * dt_s
        # Arrivals in this step, each to a ready replica at random.
        live = [r for r in replicas if not r.draining and r.ready_s <= t]
        while nxt < n and order[nxt] < t + dt_s:
            target = live[int(rng.integers(len(live)))] if live else None
            if target is None:
                # No replica ready (only possible with min 0): the request waits nowhere and
                # fails, as one sent to a Service with no endpoints does.
                nxt += 1
                continue
            target.queue.append(nxt)
            nxt += 1
        for r in replicas:
            if r.gone_s is not None or r.ready_s > t:
                continue
            _advance(r, t, dt_s, order, work, latency, server)
            if r.draining and not r.busy():
                r.gone_s = t
        if step >= steps:
            continue
        if step % scrape_every == 0:
            up = [r for r in replicas if r.gone_s is None and r.ready_s <= t]
            seen = (sum(len(r.running) for r in up), sum(len(r.queue) for r in up))
        if step % sync_every == 0 and step > 0:
            asked = _hpa(t, replicas, seen, scaler, proposals, ups, downs)
            current = sum(1 for r in replicas if not r.draining and r.gone_s is None)
            if asked > current:
                for _ in range(asked - current):
                    replicas.append(_Replica(asked_s=t, ready_s=t + server.startup_s))
                ups.append((t, asked - current))
                events.append((t, asked))
            elif asked < current:
                active = [r for r in replicas if not r.draining and r.gone_s is None]
                active.sort(key=lambda r: (r.ready_s <= t, -r.asked_s))
                for r in active[: current - asked]:
                    r.draining = True
                    if not r.busy() or r.ready_s > t:
                        r.gone_s = t
                downs.append((t, current - asked))
                events.append((t, asked))
    end = t + dt_s
    cost = sum((r.gone_s if r.gone_s is not None else end) - r.asked_s for r in replicas)
    peak = max(c for _, c in events)
    return Result(
        latency_s=latency,
        replica_seconds=cost,
        max_replicas_seen=peak,
        scale_events=tuple(events),
    )


def _advance(
    r: _Replica,
    t: float,
    dt_s: float,
    order: NDArray[np.float64],
    work: NDArray[np.float64],
    latency: NDArray[np.float64],
    server: Server,
) -> None:
    while r.queue and len(r.running) < server.max_num_seqs:
        i = r.queue.popleft()
        r.running.append(i)
        r.prefill.append(server.prefill_s)
        r.tokens.append(float(work[i]))
    running = len(r.running)
    if running:
        step_ms = server.decode_ms + server.decode_ms_per_running * (running - 1)
        prefilling = sum(1 for pre in r.prefill if pre > 0)
        per_step_tokens = dt_s * 1000 / step_ms / (1 + prefilling * server.prefill_stall)
        keep_run: list[int] = []
        keep_pre: list[float] = []
        keep_tok: list[float] = []
        for i, pre, tok in zip(r.running, r.prefill, r.tokens, strict=True):
            if t + dt_s - order[i] > server.timeout_s:
                continue  # failed: latency stays inf
            if pre > 0:
                pre -= dt_s
            else:
                tok -= per_step_tokens
            if tok <= 0:
                latency[i] = t + dt_s - order[i]
                continue
            keep_run.append(i)
            keep_pre.append(pre)
            keep_tok.append(tok)
        r.running, r.prefill, r.tokens = keep_run, keep_pre, keep_tok
    # A request that waited past its timeout has failed before it ran.
    while r.queue and t + dt_s - order[r.queue[0]] > server.timeout_s:
        r.queue.popleft()


def _hpa(
    t: float,
    replicas: list[_Replica],
    seen: tuple[int, int],
    s: Scaler,
    proposals: deque[tuple[float, int]],
    ups: deque[tuple[float, int]],
    downs: deque[tuple[float, int]],
) -> int:
    current = sum(1 for r in replicas if not r.draining and r.gone_s is None)
    proposal = max(
        _propose(seen[0], s.running_threshold, current),
        _propose(seen[1], s.waiting_threshold, current),
    )
    proposal = min(max(proposal, s.min_replicas), s.max_replicas)
    proposals.append((t, proposal))
    while proposals and proposals[0][0] < t - s.scale_down_stabilization_s:
        proposals.popleft()
    if proposal > current:
        while ups and ups[0][0] <= t - s.scale_up_period_s:
            ups.popleft()
        room = s.scale_up_pods - sum(k for _, k in ups)
        return current + max(0, min(proposal - current, room))
    # Down: the highest proposal over the stabilization window.
    stable = max(p for _, p in proposals)
    if stable < current:
        while downs and downs[0][0] <= t - s.scale_down_period_s:
            downs.popleft()
        room = s.scale_down_pods - sum(k for _, k in downs)
        return current - max(0, min(current - stable, room))
    return current


def _propose(total: int, threshold: float, current: int) -> int:
    if current > 0 and abs(total / current / threshold - 1) <= TOLERANCE:
        return current
    return math.ceil(total / threshold)
