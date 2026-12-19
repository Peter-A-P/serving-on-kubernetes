"""The open loop does not slow down for a slow server; failures are kept; retries refused."""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import httpx
import pytest
import uvicorn
from boundary import ChatRequest, ChatResponse, Gateway, Mode
from boundary.config import load_config
from boundary.errors import ProviderError

from ballast.replay.client import (
    RetriesOn,
    Scheduled,
    closed_loop,
    open_loop,
    refuse_retries,
)
from ballast.replay.mock import MockSettings, app


def schedule(n: int, spacing_s: float) -> list[Scheduled]:
    return [
        Scheduled(request_id=f"r{i}", offset_s=i * spacing_s, arrival_us=i, filing_id=f"f{i % 3}")
        for i in range(n)
    ]


def build(item: Scheduled) -> ChatRequest:
    return ChatRequest(
        model="served/mock",
        messages=[{"role": "user", "content": "x" * 4000}],
        max_tokens=64,
        temperature=0.0,
    )


class SlowServer:
    """A caller whose every response takes `latency_s`, and which can fail on cue."""

    def __init__(
        self,
        latency_s: float,
        fail: set[str] | None = None,
        retried: set[str] | None = None,
        dropped: set[str] | None = None,
    ) -> None:
        self.latency_s = latency_s
        self.fail = fail or set()
        self.dropped = dropped or set()
        self.retried = retried or set()
        self.seen: list[str] = []

    async def achat_stream(
        self,
        request: ChatRequest,
        *,
        purpose: str,
        run_id: str | None = None,
        mode: Mode = Mode.STANDARD,
    ) -> ChatResponse:
        rid = str(len(self.seen))
        self.seen.append(rid)
        await asyncio.sleep(self.latency_s)
        if f"r{rid}" in self.fail:
            raise ProviderError("connection dropped", 0, "")
        if f"r{rid}" in self.dropped:
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return cast(
            ChatResponse,
            SimpleNamespace(
                ok=True,
                status=200,
                retries=1 if f"r{rid}" in self.retried else 0,
                ttft_ms=self.latency_s * 500,
                headers={"X-Ballast-Replica": "pod-a"},
                text='{"a": 1}',
                usage=SimpleNamespace(input_tokens=1000, output_tokens=8),
                call_uid=f"uid-{rid}",
            ),
        )


def test_sender_keeps_schedule_when_server_is_slow() -> None:
    # 40 requests 25 ms apart against a server that takes 1.5 s each: a closed loop would
    # send the second request 1.5 s late. The open loop must send all 40 within the first
    # second, each within a few milliseconds of its time.
    result = asyncio.run(
        open_loop(
            SlowServer(1.5), schedule(40, 0.025), build, run_id="t", purpose="test", timeout_s=10
        )
    )
    sent = [r.sent_s for r in result.records]
    assert max(sent) < 1.1
    assert result.max_send_lag_s < 0.05
    assert all(r.first_token_s is not None and r.done_s > 1.4 for r in result.records)
    assert result.peak_in_flight == 40
    assert result.records[0].replica == "pod-a"


def test_failures_and_timeouts_are_records_not_gaps() -> None:
    server = SlowServer(0.05, fail={"r1"})
    result = asyncio.run(
        open_loop(server, schedule(3, 0.01), build, run_id="t", purpose="test", timeout_s=5)
    )
    assert len(result.records) == 3
    assert [r.ok for r in result.records] == [True, False, True]
    assert result.records[1].status.startswith("error:")

    slow = asyncio.run(
        open_loop(
            SlowServer(0.5), schedule(2, 0.01), build, run_id="t", purpose="test", timeout_s=0.1
        )
    )
    assert [r.status for r in slow.records] == ["timeout", "timeout"]
    assert slow.failed == 2


def test_a_connection_the_server_drops_is_a_failed_record_not_a_crash() -> None:
    # Seen on EKS: a replica went away mid-stream and httpx's RemoteProtocolError, not the
    # gateway's ProviderError, reached the sender and ended the whole replay.
    server = SlowServer(0.01, dropped={"r1"})
    result = asyncio.run(
        open_loop(server, schedule(3, 0.01), build, run_id="t", purpose="test", timeout_s=5)
    )
    assert [r.ok for r in result.records] == [True, False, True]
    assert result.records[1].status == "error:RemoteProtocolError"


def test_a_retried_response_counts_as_failed() -> None:
    result = asyncio.run(
        open_loop(
            SlowServer(0.01, retried={"r0"}),
            schedule(2, 0.0),
            build,
            run_id="t",
            purpose="t",
            timeout_s=5,
        )
    )
    assert result.records[0].status == "retried"
    assert not result.records[0].ok
    assert result.records[1].ok


def test_unsorted_schedule_refused() -> None:
    bad = list(reversed(schedule(3, 0.1)))
    with pytest.raises(ValueError, match="sorted"):
        asyncio.run(open_loop(SlowServer(0), bad, build, run_id="t", purpose="t", timeout_s=1))


# --- Through the real gateway, against the mock -------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def mock_url() -> Iterator[str]:
    port = _free_port()
    settings = MockSettings(
        max_num_seqs=1, prefill_ms_per_1k=0, decode_ms_per_token=10, output_tokens=10
    )
    server = uvicorn.Server(
        uvicorn.Config(app(settings), host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("mock did not start")
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/v1"
    server.should_exit = True
    thread.join(timeout=5)


def _boundary(tmp_path: Path, base_url: str, attempts: int) -> Path:
    (tmp_path / "caps.yaml").write_text(
        "version: 1\nportfolio_monthly_usd: 400\nprojects:\n"
        "  serving-on-kubernetes:\n    monthly_usd: 1\n"
    )
    cfg = tmp_path / "boundary.yaml"
    cfg.write_text(
        "version: 1\nprices: builtin\ncaps: caps.yaml\n"
        "providers:\n  served:\n    kind: openai_compat\n"
        f"    base_url: {base_url}\n    self_hosted: true\n"
        "routes: {}\n"
        f"ledger:\n  path: {(tmp_path / 'ledger.sqlite').as_posix()}\n"
        f"cache:\n  enabled: false\nretry:\n  max_attempts: {attempts}\n"
    )
    return cfg


def test_refuses_a_gateway_with_retries_on(tmp_path: Path) -> None:
    with pytest.raises(RetriesOn):
        refuse_retries(load_config(_boundary(tmp_path, "http://127.0.0.1:9/v1", attempts=4)))
    refuse_retries(load_config(_boundary(tmp_path, "http://127.0.0.1:9/v1", attempts=1)))


def test_through_the_gateway_the_mock_queues_and_the_sender_does_not(
    tmp_path: Path, mock_url: str
) -> None:
    cfg = _boundary(tmp_path, mock_url, attempts=1)
    refuse_retries(load_config(cfg))
    gateway = Gateway.from_config(cfg, project="serving-on-kubernetes")
    # One slot, ~0.1 s a request, six requests 20 ms apart: the server queues them and
    # answers about 0.1 s apart; the sender still sends all six in the first 0.15 s.
    result = asyncio.run(
        open_loop(gateway, schedule(6, 0.02), build, run_id="it", purpose="test", timeout_s=10)
    )
    assert all(r.ok for r in result.records), [r.status for r in result.records]
    assert max(r.sent_s for r in result.records) < 0.2
    done = sorted(r.done_s for r in result.records)
    assert done[-1] - done[0] > 0.35
    assert all(r.replica for r in result.records)
    assert all(r.first_token_s is not None for r in result.records)


def test_the_closed_loop_holds_its_concurrency_and_keeps_the_order() -> None:
    """Four workers over twelve requests of 0.05 s: three rounds, never more than four in
    flight, and the records in the order given whatever order they finished in."""
    server = SlowServer(0.05, fail={"r5"})
    t0 = time.monotonic()
    result = asyncio.run(
        closed_loop(
            server, schedule(12, 0.0), build, concurrency=4, run_id="c", purpose="t", timeout_s=5
        )
    )
    elapsed = time.monotonic() - t0
    assert [r.request_id for r in result.records] == [f"r{i}" for i in range(12)]
    assert result.peak_in_flight == 4
    assert 0.14 < elapsed < 0.5
    assert result.failed == 1  # kept, not dropped


def test_one_worker_is_one_at_a_time() -> None:
    server = SlowServer(0.02)
    result = asyncio.run(
        closed_loop(
            server, schedule(5, 0.0), build, concurrency=1, run_id="c", purpose="t", timeout_s=5
        )
    )
    assert result.peak_in_flight == 1
    sent = [r.sent_s for r in result.records]
    done = [r.done_s for r in result.records]
    assert all(s >= d for s, d in zip(sent[1:], done[:-1], strict=True))
