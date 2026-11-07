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


def main() -> None:
    app()
