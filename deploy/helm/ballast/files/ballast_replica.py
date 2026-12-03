"""Names the replica on every response, as the mock does (ballast/replay/mock.py), so the replay
client can record which pod answered and join it to Kubernetes' events.

Loaded into vLLM's own server with `--middleware ballast_replica.add_replica` from a ConfigMap
(templates/configmap-middleware.yaml); vLLM registers a coroutine function as HTTP middleware.
It runs in vLLM's Python, so it imports nothing beyond the standard library. It sets one header
before the body starts and never touches the body, so it does not change what is measured.
"""

from __future__ import annotations

import os
import socket
from collections.abc import Awaitable, Callable
from typing import Any

HEADER = "x-ballast-replica"
REPLICA = os.environ.get("HOSTNAME") or socket.gethostname()


async def add_replica(request: Any, call_next: Callable[[Any], Awaitable[Any]]) -> Any:
    response = await call_next(request)
    response.headers[HEADER] = REPLICA
    return response
