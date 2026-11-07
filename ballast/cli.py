"""`ballast`: the command line. Commands are added as the weeks in PLAN.md section 6 build them."""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict
from pathlib import Path

import typer

from ballast.trace import fetch as trace_fetch
from ballast.trace import thin as trace_thin
from ballast.trace import windows as trace_windows

app = typer.Typer(no_args_is_help=True, add_completion=False)
trace_app = typer.Typer(no_args_is_help=True, help="The Azure LLM inference traces.")
windows_app = typer.Typer(no_args_is_help=True, help="The sealed replay windows.")
mock_app = typer.Typer(no_args_is_help=True, help="The CPU mock of a vLLM server.")
app.add_typer(trace_app, name="trace")
app.add_typer(windows_app, name="windows")
app.add_typer(mock_app, name="mock")

DATA = Path("data/trace")
SEALED = Path("seal/windows.json")


@trace_app.command("fetch")
def trace_fetch_cmd(
    key: str = typer.Argument(
        trace_fetch.HEADLINE, help="One of: " + ", ".join(trace_fetch.SOURCES)
    ),
    data_dir: Path = typer.Option(DATA, help="Where raw trace files go (gitignored)."),
) -> None:
    """Fetch a trace, verify its checksum, and parse it once."""
    arrivals = trace_fetch.load(key, data_dir)
    typer.echo(f"{key}: {len(arrivals):,} arrivals, {arrivals.reordered:,} reordered")


@trace_app.command("shape")
def trace_shape_cmd(
    p: float = typer.Option(..., help="Thinning probability."),
    window: str = typer.Option("busiest", help="A sealed window's name."),
    seed: int = typer.Option(20261107, help="Thinning seed."),
    data_dir: Path = typer.Option(DATA),
    sealed: Path = typer.Option(SEALED),
) -> None:
    """What thinning a sealed window by p keeps: share, gap shape and minute-binned rate."""
    seal = trace_windows.read(sealed)
    arrivals = trace_fetch.load(seal.source, data_dir)
    w = seal.window(window)
    inside = arrivals.between(w.start_us, w.end_us)
    t = inside.seconds(w.start_us)
    report = trace_thin.shape(t, t[trace_thin.thin(len(inside), p, seed).kept], p)
    typer.echo(json.dumps(asdict(report), indent=2))


@windows_app.command("seal")
def windows_seal_cmd(
    seed: int = typer.Option(..., help="The seed, committed with the result."),
    key: str = typer.Option(trace_fetch.HEADLINE),
    data_dir: Path = typer.Option(DATA),
    out: Path = typer.Option(SEALED),
) -> None:
    """Choose the three windows by rule and seed, and write the sealed file. Once."""
    source = trace_fetch.SOURCES[key]
    arrivals = trace_fetch.load(key, data_dir)
    sealed = trace_windows.seal(
        arrivals, source_sha256=source.sha256, seed=seed, sealed_on=dt.date.today()
    )
    trace_windows.write(sealed, out)
    for w in sealed.windows:
        typer.echo(
            f"{w.name:8} {w.start_utc}  {w.arrivals:7,} arrivals  {w.mean_rate_per_s:6.2f}/s"
        )


@windows_app.command("show")
def windows_show_cmd(sealed: Path = typer.Option(SEALED)) -> None:
    """Print the sealed windows, after checking the seal."""
    seal = trace_windows.read(sealed)
    typer.echo(f"{seal.source} sealed {seal.sealed_on} with seed {seal.seed}")
    for w in seal.windows:
        typer.echo(
            f"{w.name:8} {w.start_utc}  {w.arrivals:7,} arrivals  {w.mean_rate_per_s:6.2f}/s"
        )


@mock_app.command("serve")
def mock_serve_cmd(
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8000),
) -> None:
    """Serve the mock, configured from MOCK_* environment variables (ballast/replay/mock.py)."""
    import uvicorn

    from ballast.replay.mock import app as mock_app_factory

    uvicorn.run(mock_app_factory(), host=host, port=port, log_level="warning")


@app.command("replay")
def replay_cmd(
    configuration: str = typer.Option(..., help="A, B, C or D (PLAN.md 2.6), or dev."),
    window: str = typer.Option(..., help="A sealed window: busiest, ramp or quiet."),
    p: float = typer.Option(..., help="Thinning probability, printed beside every number."),
    base_url: str = typer.Option(..., help="The server's OpenAI-compatible base URL."),
    out: Path = typer.Option(..., help="Directory for run.json, records.jsonl, result.json."),
    seed: int = typer.Option(20261107, help="Thinning seed."),
    served_model: str = typer.Option("smallprint-2b"),
    timeout_s: float = typer.Option(120.0, help="A request past this is a failed answer."),
    environment: str = typer.Option("development", help="'measured' only inside a session."),
    limit_s: float | None = typer.Option(None, help="Development only: replay the first N s."),
    data_dir: Path = typer.Option(Path("data")),
    sealed: Path = typer.Option(SEALED),
) -> None:
    """Replay a sealed window open loop through the gateway and write one record per request."""
    import uuid

    from ballast.replay.run import replay

    if environment == "measured" and limit_s is not None:
        raise typer.BadParameter(
            "a measured replay is the whole window; --limit-s is for development"
        )
    run_id = f"{configuration}-{window}-{uuid.uuid4().hex[:8]}"
    result = replay(
        run_id=run_id,
        configuration=configuration,
        window_name=window,
        p=p,
        seed=seed,
        base_url=base_url,
        served_model=served_model,
        out_dir=out,
        data_dir=data_dir,
        sealed_path=sealed,
        timeout_s=timeout_s,
        environment=environment,
        limit_s=limit_s,
    )
    typer.echo(
        f"{run_id}: {len(result.records)} requests, {result.failed} failed, "
        f"max send lag {result.max_send_lag_s * 1000:.1f} ms, peak in flight {result.peak_in_flight}"
        + (" (POOL-BOUND)" if result.pool_bound else "")
    )


def main() -> None:
    app()
