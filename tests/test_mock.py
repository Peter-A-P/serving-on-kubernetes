"""The mock queues as vLLM does and reports the queue under vLLM's metric names."""

from __future__ import annotations

import asyncio
import json
import re

import httpx

from ballast.replay.mock import MockSettings, app


def _gauge(text: str, name: str) -> int:
    match = re.search(rf"^{re.escape(name)}\{{[^}}]*\}} (\d+)$", text, re.MULTILINE)
    assert match, f"{name} missing from /metrics"
    return int(match.group(1))


async def _scenario() -> tuple[int, int, int, int, list[str]]:
    settings = MockSettings(
        max_num_seqs=1, prefill_ms_per_1k=0, decode_ms_per_token=20, output_tokens=10
    )
    transport = httpx.ASGITransport(app=app(settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:
        body = {
            "model": "mock",
            "messages": [{"role": "user", "content": "x"}],
            "stream": True,
            "stream_options": {"include_usage": True},
        }

        async def one() -> list[str]:
            async with client.stream("POST", "/v1/chat/completions", json=body) as r:
                return [line async for line in r.aiter_lines() if line.startswith("data: ")]

        tasks = [asyncio.create_task(one()) for _ in range(3)]
        await asyncio.sleep(0.1)
        mid = (await client.get("/metrics")).text
        streams = await asyncio.gather(*tasks)
        end = (await client.get("/metrics")).text
    return (
        _gauge(mid, "vllm:num_requests_waiting"),
        _gauge(mid, "vllm:num_requests_running"),
        _gauge(end, "vllm:num_requests_waiting"),
        _gauge(end, "vllm:num_requests_running"),
        streams[0],
    )


def test_queue_and_metrics() -> None:
    waiting_mid, running_mid, waiting_end, running_end, events = asyncio.run(_scenario())
    assert (waiting_mid, running_mid) == (2, 1)
    assert (waiting_end, running_end) == (0, 0)
    assert events[-1] == "data: [DONE]"
    usage = json.loads(events[-2].removeprefix("data: "))
    assert usage["usage"]["completion_tokens"] == 10


async def _two_together(per_running: float) -> float:
    settings = MockSettings(
        max_num_seqs=2,
        prefill_ms_per_1k=0,
        decode_ms_per_token=20,
        decode_ms_per_running=per_running,
        output_tokens=20,
    )
    transport = httpx.ASGITransport(app=app(settings))
    body = {"model": "mock", "messages": [{"role": "user", "content": "x"}], "stream": True}
    async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:

        async def one() -> None:
            async with client.stream("POST", "/v1/chat/completions", json=body) as r:
                async for _ in r.aiter_lines():
                    pass

        start = asyncio.get_running_loop().time()
        await asyncio.gather(one(), one())
        return asyncio.get_running_loop().time() - start


def test_a_fuller_batch_decodes_slower() -> None:
    # Two requests side by side, 20 tokens each: 20 ms a token when the batch does not slow,
    # 20 + 40 ms with one beside it, so three times as long.
    alone = asyncio.run(_two_together(0))
    shared = asyncio.run(_two_together(40))
    assert shared > 2 * alone


def test_a_starting_replica_is_not_ready() -> None:
    async def health(startup_s: float) -> int:
        transport = httpx.ASGITransport(app=app(MockSettings(startup_s=startup_s)))
        async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:
            return (await client.get("/health")).status_code

    assert asyncio.run(health(600)) == 503
    assert asyncio.run(health(0)) == 200


def test_a_long_answer_decodes_every_token() -> None:
    # The canned answer is 36 characters; 120 tokens must still take 120 decode steps, or the
    # mock serves a fitted 210-token answer in a sixth of the time (it did, until 2026-12-03).
    async def seconds() -> float:
        settings = MockSettings(prefill_ms_per_1k=0, decode_ms_per_token=5, output_tokens=120)
        transport = httpx.ASGITransport(app=app(settings))
        async with httpx.AsyncClient(transport=transport, base_url="http://mock") as client:
            body = {"model": "mock", "messages": [{"role": "user", "content": "x"}]}
            start = asyncio.get_running_loop().time()
            r = await client.post("/v1/chat/completions", json=body)
            assert r.json()["usage"]["completion_tokens"] == 120
            return asyncio.get_running_loop().time() - start

    assert asyncio.run(seconds()) >= 0.6
