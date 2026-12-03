"""The replay's gateway: retries off, read timeout equal to the replay's, a pool no queue fills.

Both settings were found by overloading the mock on the laptop (2026-11-07): with the
gateway's default 128-connection pool every failure came past 128 in flight, and with its
default 120 s read timeout every remaining failure came at exactly 120 s. Neither was the
server's doing, so neither may decide a measured answer.
"""

from __future__ import annotations

from pathlib import Path

import pytest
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


def _replay_on(windows: Path, environment: str, tmp_path: Path) -> None:
    from ballast.replay.run import replay

    replay(
        run_id="t",
        configuration="dev",
        window_name="quiet",
        p=0.1,
        seed=1,
        base_url="http://unused/v1",
        served_model="m",
        out_dir=tmp_path / "out",
        data_dir=tmp_path,
        sealed_path=windows,
        timeout_s=1,
        environment=environment,
    )


def test_the_tuning_hours_are_never_measured(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="measured replay uses the sealed windows"):
        _replay_on(Path("tune/windows.json"), "measured", tmp_path)


def test_a_copy_of_the_seal_cannot_tune_on_a_sealed_hour(tmp_path: Path) -> None:
    from ballast.trace.windows import SealedHourRefused

    copy = tmp_path / "windows.json"
    copy.write_text(Path("seal/windows.json").read_text())
    with pytest.raises(SealedHourRefused):
        _replay_on(copy, "development", tmp_path)
