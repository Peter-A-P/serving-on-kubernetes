"""A CPU mock of a vLLM server: its OpenAI-compatible API, its queue, and its queue metric.

For development only (CLAUDE.md: nothing timed is reported from the laptop). It exists so the
Helm chart, the KEDA trigger, Prometheus and the replay client can be exercised on k3d for
free, and GPU hours are spent measuring rather than debugging YAML.

What it imitates, and only that:

- `POST /v1/chat/completions`, streamed as server-sent events in vLLM's shape, with the
  final usage event `stream_options.include_usage` asks for, or as one JSON body;
- a scheduler with `max_num_seqs` slots: a request beyond them waits, as vLLM's does;
- `GET /metrics` with `vllm:num_requests_waiting` and `vllm:num_requests_running`, the
  gauges the KEDA trigger reads, under vLLM's metric names and `model_name` label;
- a service time of `prefill_ms_per_1k` per thousand prompt characters' worth of tokens
  plus `decode_ms_per_token` per generated token, so a long filing is slower than a short
  one and a full server queues;
- a batch that slows as it fills: each token takes `decode_ms_per_running` longer for every
  other request running beside it, as a GPU's decode step does, and `1 + prefill_stall` times
  as long for each prompt being prefilled beside it; answer lengths spread around
  `output_tokens` with lognormal sigma `work_sigma` (docs/mock.md has the L4's, the same as
  ballast/tune/sim.py's);
- a cold start: `/health` answers 503 for `startup_s` after the process starts, so a new
  replica takes as long to join the Service as a GPU replica does (a node, the image, the
  weights, the load), and the scaler sees that delay on k3d;
- an `x-ballast-replica` header naming the pod, so the client can record which replica
  answered.

The answer it returns is a fixed JSON object. It is not graded and it is not meant to be.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import socket
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

ANSWER = '{"note": "mock answer, not graded"}'


@dataclass
class MockSettings:
    model: str = "mock"
    max_num_seqs: int = 4
    prefill_ms_per_1k: float = 20.0
    decode_ms_per_token: float = 10.0
    decode_ms_per_running: float = 0.0
    prefill_stall: float = 0.0
    output_tokens: int = 24
    work_sigma: float = 0.0
    startup_s: float = 0.0
    replica: str = field(default_factory=lambda: os.environ.get("HOSTNAME") or socket.gethostname())

    @classmethod
    def from_env(cls) -> MockSettings:
        def num(name: str, default: float) -> float:
            raw = os.environ.get(name)
            return float(raw) if raw else default

        return cls(
            model=os.environ.get("MOCK_MODEL", "mock"),
            max_num_seqs=int(num("MOCK_MAX_NUM_SEQS", 4)),
            prefill_ms_per_1k=num("MOCK_PREFILL_MS_PER_1K", 20.0),
            decode_ms_per_token=num("MOCK_DECODE_MS_PER_TOKEN", 10.0),
            decode_ms_per_running=num("MOCK_DECODE_MS_PER_RUNNING", 0.0),
            prefill_stall=num("MOCK_PREFILL_STALL", 0.0),
            output_tokens=int(num("MOCK_OUTPUT_TOKENS", 24)),
            work_sigma=num("MOCK_WORK_SIGMA", 0.0),
            startup_s=num("MOCK_STARTUP_S", 0.0),
        )


class MockServer:
    def __init__(self, settings: MockSettings) -> None:
        self.settings = settings
        self.slots = asyncio.Semaphore(settings.max_num_seqs)
        self.waiting = 0
        self.running = 0
        self.prefilling = 0
        self.served = 0
        self.rng = random.Random()
        self.started = time.monotonic()

    def output_tokens(self) -> int:
        s = self.settings
        if s.work_sigma <= 0:
            return s.output_tokens
        return max(1, round(s.output_tokens * self.rng.lognormvariate(0.0, s.work_sigma)))

    def prompt_tokens(self, body: dict[str, object]) -> int:
        messages = body.get("messages")
        chars = 0
        if isinstance(messages, list):
            for m in messages:
                if isinstance(m, dict):
                    chars += len(str(m.get("content", "")))
        # About four characters a token, which is what 06's filings come to on Gemma's
        # tokenizer within a few percent; good enough for a mock's service time.
        return max(1, chars // 4)

    async def _serve(self, prompt_tokens: int, n_out: int) -> AsyncIterator[str]:
        """Yield the answer in pieces, holding a slot for as long as the mock 'computes'."""
        s = self.settings
        self.waiting += 1
        try:
            await self.slots.acquire()
        finally:
            self.waiting -= 1
        self.running += 1
        try:
            self.prefilling += 1
            try:
                await asyncio.sleep(s.prefill_ms_per_1k * prompt_tokens / 1000 / 1000)
            finally:
                self.prefilling -= 1
            pieces = _split(ANSWER, n_out)
            for piece in pieces:
                step = s.decode_ms_per_token + s.decode_ms_per_running * (self.running - 1)
                step *= 1 + self.prefilling * s.prefill_stall
                await asyncio.sleep(step / 1000)
                yield piece
            self.served += 1
        finally:
            self.running -= 1
            self.slots.release()

    async def chat(self, request: Request) -> Response:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "body must be an object"}, status_code=400)
        prompt_tokens = self.prompt_tokens(body)
        rid = f"chatcmpl-{uuid.uuid4().hex[:16]}"
        created = int(time.time())
        model = str(body.get("model") or self.settings.model)
        headers = {"x-ballast-replica": self.settings.replica}
        n_out = self.output_tokens()
        usage = {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": n_out,
            "total_tokens": prompt_tokens + n_out,
        }

        if not body.get("stream"):
            text = "".join([piece async for piece in self._serve(prompt_tokens, n_out)])
            return JSONResponse(
                {
                    "id": rid,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": usage,
                },
                headers=headers,
            )

        include_usage = bool(
            isinstance(body.get("stream_options"), dict)
            and body["stream_options"].get("include_usage")
        )

        async def events() -> AsyncIterator[bytes]:
            def chunk(delta: dict[str, str], finish: str | None) -> bytes:
                payload = {
                    "id": rid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
                return f"data: {json.dumps(payload)}\n\n".encode()

            first = True
            async for piece in self._serve(prompt_tokens, n_out):
                delta = {"role": "assistant", "content": piece} if first else {"content": piece}
                first = False
                yield chunk(delta, None)
            yield chunk({}, "stop")
            if include_usage:
                tail = {
                    "id": rid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [],
                    "usage": usage,
                }
                yield f"data: {json.dumps(tail)}\n\n".encode()
            yield b"data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream", headers=headers)

    async def metrics(self, request: Request) -> Response:
        label = f'model_name="{self.settings.model}"'
        text = (
            "# HELP vllm:num_requests_waiting Number of requests waiting to be processed.\n"
            "# TYPE vllm:num_requests_waiting gauge\n"
            f"vllm:num_requests_waiting{{{label}}} {self.waiting}\n"
            "# HELP vllm:num_requests_running Number of requests in model execution batches.\n"
            "# TYPE vllm:num_requests_running gauge\n"
            f"vllm:num_requests_running{{{label}}} {self.running}\n"
        )
        return PlainTextResponse(text, media_type="text/plain; version=0.0.4")

    async def models(self, request: Request) -> Response:
        return JSONResponse(
            {"object": "list", "data": [{"id": self.settings.model, "object": "model"}]}
        )

    async def health(self, request: Request) -> Response:
        if time.monotonic() - self.started < self.settings.startup_s:
            return PlainTextResponse("starting", status_code=503)
        return PlainTextResponse("ok")


def _split(text: str, n: int) -> list[str]:
    """Exactly `n` pieces (at least one): the text first, then empty tokens, so a request
    decodes for its full `n` steps however short the canned answer is."""
    n = max(1, n)
    k = min(n, len(text))
    size, extra = divmod(len(text), k)
    out: list[str] = []
    i = 0
    for j in range(k):
        step = size + (1 if j < extra else 0)
        out.append(text[i : i + step])
        i += step
    return out + [""] * (n - k)


def app(settings: MockSettings | None = None) -> Starlette:
    server = MockServer(settings or MockSettings.from_env())
    application = Starlette(
        routes=[
            Route("/v1/chat/completions", server.chat, methods=["POST"]),
            Route("/v1/models", server.models, methods=["GET"]),
            Route("/metrics", server.metrics, methods=["GET"]),
            Route("/health", server.health, methods=["GET"]),
        ]
    )
    application.state.mock = server
    return application
