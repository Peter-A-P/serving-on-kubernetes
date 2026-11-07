"""The replay's gateway: retries off, read timeout equal to the replay's, a pool no queue fills.

Both settings were found by overloading the mock on the laptop (2026-11-07): with the
gateway's default 128-connection pool every failure came past 128 in flight, and with its
default 120 s read timeout every remaining failure came at exactly 120 s. Neither was the
server's doing, so neither may decide a measured answer.
"""

from __future__ import annotations

from pathlib import Path

from boundary.config import load_config

from ballast.replay.client import REPLAY_POOL, refuse_retries, replay_transport
from ballast.replay.run import write_gateway_config


def test_gateway_config_has_retries_off_and_the_replay_timeout(tmp_path: Path) -> None:
    config = load_config(write_gateway_config(tmp_path, "http://server:8000/v1", 900))
    refuse_retries(config)
    assert config.defaults.timeouts.read_s == 900
    assert config.providers["served"].self_hosted


def test_replay_transport_pool_is_wide(tmp_path: Path) -> None:
    config = load_config(write_gateway_config(tmp_path, "http://server:8000/v1", 900))
    transport = replay_transport(config)
    client = transport._asyncs[0]
    pool = client._transport._pool  # type: ignore[attr-defined]
    assert pool._max_connections == REPLAY_POOL
    assert client.timeout.read == 900
