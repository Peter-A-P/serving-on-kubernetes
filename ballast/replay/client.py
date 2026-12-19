"""The open-loop replay client: each request leaves at its trace time, whatever the server does.

06's client was closed-loop on purpose: it asked what one card sustains. This one asks what a
user sees when traffic arrives on its own schedule, so it is the inverse: a request is sent
at its scheduled offset whether or not the last one has returned, and a slow server makes
the queue longer, never the sender slower. The test of that is in tests/test_replay.py.

**Through the gateway, streamed, retries off.** Every call goes through `boundary` (04) as a
self-hosted `openai_compat` provider, streamed so that the gateway records time to first
token. The client refuses a gateway configuration with retries on (`refuse_retries`): a
retried request's latency includes the retry, and a replay with retries on is measuring the
retry policy. If a response still reports a retry, it is recorded as failed.

**A failure is an answer that was not correct.** A request that errors, times out or was
retried gets a record with `ok=False`; nothing is dropped (CLAUDE.md).

**One record per request**: scheduled, sent, first token and last token, as seconds after
the replay's start on the client's monotonic clock, plus the wall-clock start so the records
join to Kubernetes events; status, retries, the answer text, token counts, and the replica
that answered when the server names it.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import itertools
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from typing import Protocol

import httpx
from boundary import ChatRequest, ChatResponse, Mode
from boundary.config import BoundaryConfig
from boundary.errors import ProviderError
from boundary.transport import Transport
from pydantic import BaseModel, ConfigDict

#: Connections the replay's gateway transport admits to one host. The gateway's own default
#: is 128 (boundary/transport.py, POOL_LIMITS), sized for 06's closed loop of 64. An open
#: loop against an overloaded server holds more than that in flight, and the 129th request
#: then waits for a connection inside the client and fails with a pool timeout after ten
#: seconds: a failure the client made, not the server. Found on the laptop 2026-11-07, where
#: every one of 72 failures in a mock replay came at 131 or more in flight. So the replay
#: injects a transport whose pool is far above any queue it could meet, and flags a run
#: that reaches it anyway.
REPLAY_POOL = 4096


def replay_transport(config: BoundaryConfig) -> Transport:
    """The gateway's transport with the pool widened to REPLAY_POOL and nothing else changed:
    the same timeouts, no redirects, HTTP/1.1, no retries."""
    t = config.defaults.timeouts
    timeout = httpx.Timeout(connect=t.connect_s, read=t.read_s, write=t.read_s, pool=t.connect_s)
    client = httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=REPLAY_POOL, max_keepalive_connections=REPLAY_POOL),
    )
    return Transport(t, async_client=client)


class RetriesOn(ValueError):
    """The gateway configuration would retry; a measured replay refuses it."""


def refuse_retries(config: BoundaryConfig) -> None:
    if config.retry.max_attempts != 1:
        raise RetriesOn(
            f"retry.max_attempts is {config.retry.max_attempts}; every measured replay runs "
            "with retries off (max_attempts: 1), see CLAUDE.md"
        )


class StreamCaller(Protocol):
    """What the client needs from the gateway. `boundary.Gateway` satisfies it."""

    async def achat_stream(
        self,
        request: ChatRequest,
        *,
        purpose: str,
        run_id: str | None = ...,
        mode: Mode = ...,
    ) -> ChatResponse: ...


class Scheduled(BaseModel):
    """One request in a replay schedule."""

    model_config = ConfigDict(frozen=True)

    request_id: str
    #: Seconds after the replay's start at which the request must leave.
    offset_s: float
    #: The trace arrival it came from, integer microseconds since the epoch (UTC).
    arrival_us: int
    filing_id: str


class RequestRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    request_id: str
    filing_id: str
    scheduled_s: float
    sent_s: float
    first_token_s: float | None
    done_s: float
    #: "ok", "http_<code>", "timeout", "error:<type>", or "retried".
    status: str
    ok: bool
    retries: int
    answer: str | None
    input_tokens: int
    output_tokens: int
    replica: str | None
    in_flight_at_send: int
    ledger_call_uid: str | None


class ReplayResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    started_at_utc: str
    timeout_s: float
    records: tuple[RequestRecord, ...]
    #: The latest any request left after its scheduled time, in seconds.
    max_send_lag_s: float
    peak_in_flight: int
    #: True when as many requests were in flight as the replay transport's pool admits.
    pool_bound: bool

    @property
    def failed(self) -> int:
        return sum(1 for r in self.records if not r.ok)


def _status(response: ChatResponse) -> tuple[str, bool]:
    if response.retries:
        return "retried", False
    if not response.ok:
        return f"http_{response.status}", False
    return "ok", True


def _make_send(
    caller: StreamCaller,
    built: Mapping[str, ChatRequest],
    *,
    run_id: str,
    purpose: str,
    timeout_s: float,
    state: dict[str, int],
    clock: Callable[[], float],
    t0: float,
) -> Callable[[Scheduled, float, int], Coroutine[None, None, RequestRecord]]:
    """One request sent, streamed and recorded; shared by the open and the closed loop."""

    async def send(item: Scheduled, sent: float, in_flight: int) -> RequestRecord:
        response: ChatResponse | None = None
        status = "error"
        try:
            response = await asyncio.wait_for(
                caller.achat_stream(
                    built[item.request_id],
                    purpose=purpose,
                    run_id=run_id,
                    mode=Mode.STANDARD,
                ),
                timeout=timeout_s,
            )
        except TimeoutError:
            status = "timeout"
        except (ProviderError, httpx.HTTPError) as exc:
            # The gateway wraps most failures as ProviderError, but a connection the server
            # drops mid-stream (a replica going away) can reach here as httpx's own error. Either
            # way it is a request that failed, recorded, never a crash that loses the run.
            status = f"error:{type(exc).__name__}"
        finally:
            state["in_flight"] -= 1
        done = clock() - t0
        if response is None:
            return RequestRecord(
                request_id=item.request_id,
                filing_id=item.filing_id,
                scheduled_s=item.offset_s,
                sent_s=sent,
                first_token_s=None,
                done_s=done,
                status=status,
                ok=False,
                retries=0,
                answer=None,
                input_tokens=0,
                output_tokens=0,
                replica=None,
                in_flight_at_send=in_flight,
                ledger_call_uid=None,
            )
        status, ok = _status(response)
        first = sent + response.ttft_ms / 1000 if response.ttft_ms is not None else None
        headers = {k.lower(): v for k, v in (response.headers or {}).items()}
        return RequestRecord(
            request_id=item.request_id,
            filing_id=item.filing_id,
            scheduled_s=item.offset_s,
            sent_s=sent,
            first_token_s=first,
            done_s=done,
            status=status,
            ok=ok,
            retries=response.retries,
            answer=response.text,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            replica=headers.get("x-ballast-replica"),
            in_flight_at_send=in_flight,
            ledger_call_uid=response.call_uid,
        )

    return send


async def open_loop(
    caller: StreamCaller,
    schedule: Sequence[Scheduled],
    build: Callable[[Scheduled], ChatRequest],
    *,
    run_id: str,
    purpose: str,
    timeout_s: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> ReplayResult:
    """Send every request in `schedule` at its offset, open loop, and record each one."""
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    offsets = [s.offset_s for s in schedule]
    if any(b < a for a, b in itertools.pairwise(offsets)):
        raise ValueError("the schedule must be sorted by offset")

    # Requests are built before the clock starts, so building one cannot delay sending the next.
    built: Mapping[str, ChatRequest] = {s.request_id: build(s) for s in schedule}
    state = {"in_flight": 0, "peak": 0}
    max_lag = 0.0
    started_at = dt.datetime.now(dt.UTC).isoformat(timespec="microseconds")
    t0 = clock()

    send = _make_send(
        caller,
        built,
        run_id=run_id,
        purpose=purpose,
        timeout_s=timeout_s,
        state=state,
        clock=clock,
        t0=t0,
    )

    tasks: list[asyncio.Task[RequestRecord]] = []
    for item in schedule:
        delay = item.offset_s - (clock() - t0)
        if delay > 0:
            await sleep(delay)
        sent = clock() - t0
        max_lag = max(max_lag, sent - item.offset_s)
        state["in_flight"] += 1
        state["peak"] = max(state["peak"], state["in_flight"])
        tasks.append(asyncio.create_task(send(item, sent, state["in_flight"])))
    records = await asyncio.gather(*tasks)
    return ReplayResult(
        run_id=run_id,
        started_at_utc=started_at,
        timeout_s=timeout_s,
        records=tuple(records),
        max_send_lag_s=max_lag,
        peak_in_flight=state["peak"],
        pool_bound=state["peak"] >= REPLAY_POOL,
    )


async def closed_loop(
    caller: StreamCaller,
    items: Sequence[Scheduled],
    build: Callable[[Scheduled], ChatRequest],
    *,
    concurrency: int,
    run_id: str,
    purpose: str,
    timeout_s: float,
    clock: Callable[[], float] = time.monotonic,
) -> ReplayResult:
    """06's closed loop: `concurrency` workers, each sending the next request in `items` as
    soon as its last one has finished. One worker is the unloaded reference every replay's
    answers are compared with; 8, 32 and 64 are the same-answers runs (PLAN.md 2.5). Records
    come back in the order of `items`, and `scheduled_s` is when each was actually sent."""
    if concurrency < 1:
        raise ValueError("concurrency must be at least 1")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    built: Mapping[str, ChatRequest] = {s.request_id: build(s) for s in items}
    state = {"in_flight": 0, "peak": 0}
    started_at = dt.datetime.now(dt.UTC).isoformat(timespec="microseconds")
    t0 = clock()
    send = _make_send(
        caller,
        built,
        run_id=run_id,
        purpose=purpose,
        timeout_s=timeout_s,
        state=state,
        clock=clock,
        t0=t0,
    )
    order = {s.request_id: i for i, s in enumerate(items)}
    queue = iter(items)
    records: list[RequestRecord] = []

    async def worker() -> None:
        # One shared iterator: nothing awaits between taking an item and counting it in flight.
        for item in queue:
            state["in_flight"] += 1
            state["peak"] = max(state["peak"], state["in_flight"])
            sent = clock() - t0
            record = await send(
                item.model_copy(update={"offset_s": sent}), sent, state["in_flight"]
            )
            records.append(record)

    await asyncio.gather(*(worker() for _ in range(min(concurrency, len(items)))))
    records.sort(key=lambda r: order[r.request_id])
    return ReplayResult(
        run_id=run_id,
        started_at_utc=started_at,
        timeout_s=timeout_s,
        records=tuple(records),
        max_send_lag_s=0.0,
        peak_in_flight=state["peak"],
        pool_bound=state["peak"] >= REPLAY_POOL,
    )
