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
