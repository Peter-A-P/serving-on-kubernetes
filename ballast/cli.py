"""`ballast`: the command line. Commands are added as the weeks in PLAN.md section 6 build them."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any

import typer

from ballast import cost as cost_mod
from ballast import session as session_mod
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
ARRIVALS = Path("seal/arrivals.npz")
TUNE = Path("tune/windows.json")
#: The tuning hours' seed: not the seal's (2026-11-07), the day they were chosen.
TUNE_SEED = 20261203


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


@windows_app.command("extract")
def windows_extract_cmd(
    data_dir: Path = typer.Option(DATA),
    sealed: Path = typer.Option(SEALED),
    out: Path = typer.Option(ARRIVALS, help="Written once, with a .json sidecar."),
) -> None:
    """Cut the sealed windows' arrivals out of the verified trace, for replays in the cluster."""
    from ballast.trace import extract

    source = trace_fetch.SOURCES[trace_windows.read(sealed).source]
    seal = trace_windows.read(sealed, source_sha256=source.sha256)
    arrivals = trace_fetch.load(seal.source, data_dir)
    path = extract.write(extract.cut(arrivals, seal), seal, out)
    typer.echo(f"{path}: {path.stat().st_size:,} bytes")


@windows_app.command("tune")
def windows_tune_cmd(
    seed: int = typer.Option(TUNE_SEED, help="Not the seal's seed."),
    data_dir: Path = typer.Option(DATA),
    sealed: Path = typer.Option(SEALED),
    out: Path = typer.Option(TUNE),
) -> None:
    """Choose the scaler's tuning hours (the three rules, sealed hours struck out) and cut them."""
    from ballast.trace import extract

    source = trace_fetch.SOURCES[trace_windows.read(sealed).source]
    seal = trace_windows.read(sealed, source_sha256=source.sha256)
    arrivals = trace_fetch.load(seal.source, data_dir)
    tune = trace_windows.tuning(
        arrivals, seal, source_sha256=source.sha256, seed=seed, chosen_on=dt.date.today()
    )
    trace_windows.write(tune, out)
    path = extract.write(extract.cut(arrivals, tune), tune, out.with_name("arrivals.npz"))
    for w in tune.windows:
        typer.echo(
            f"{w.name:8} {w.start_utc}  {w.arrivals:7,} arrivals  {w.mean_rate_per_s:6.2f}/s"
        )
    typer.echo(f"{path}: {path.stat().st_size:,} bytes")


filings_app = typer.Typer(no_args_is_help=True, help="06's test filings (ballast/requests).")
app.add_typer(filings_app, name="filings")


@filings_app.command("fetch")
def filings_fetch_cmd(data_dir: Path = typer.Option(Path("data"))) -> None:
    """Download 06's items at the pinned revision, verify the sha256, count the test split."""
    from ballast.requests.filings import fetch_items, test_filings

    path = fetch_items(data_dir / "filings")
    typer.echo(f"{path}: {len(test_filings(path))} test filings")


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
    arrivals: Path | None = typer.Option(
        None, help="The committed extract (seal/arrivals.npz) instead of the full trace."
    ),
    upload: str | None = typer.Option(
        None, help="s3://bucket/prefix to copy the run's files to when it ends."
    ),
    run_id: str | None = typer.Option(None, help="Defaults to <configuration>-<window>-<random>."),
) -> None:
    """Replay a sealed window open loop through the gateway and write one record per request."""
    import uuid

    from ballast.replay.run import replay

    if environment == "measured" and limit_s is not None:
        raise typer.BadParameter(
            "a measured replay is the whole window; --limit-s is for development"
        )
    run_id = run_id or f"{configuration}-{window}-{uuid.uuid4().hex[:8]}"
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
        arrivals_path=arrivals,
    )
    if upload is not None:
        from ballast.replay.upload import upload_run

        for key in upload_run(out, upload, run_id):
            typer.echo(f"uploaded {key}")
    # Send to last token, a failed request counted as never finishing (development read-out;
    # the report computes its own numbers, with intervals, from records.jsonl).
    import math

    lat = sorted(r.done_s - r.sent_s if r.ok else math.inf for r in result.records)
    pct = (
        {q: lat[min(len(lat) - 1, math.ceil(q / 100 * len(lat)) - 1)] for q in (50, 95)}
        if lat
        else {}
    )
    typer.echo(
        f"{run_id}: {len(result.records)} requests, {result.failed} failed, "
        f"max send lag {result.max_send_lag_s * 1000:.1f} ms, peak in flight {result.peak_in_flight}"
        + (f", p50 {pct[50]:.2f} s, p95 {pct[95]:.2f} s" if pct else "")
        + (" (POOL-BOUND)" if result.pool_bound else "")
    )


@app.command("closed")
def closed_cmd(
    concurrency: int = typer.Option(..., help="Requests in flight: 1 is the unloaded reference."),
    kernels: str = typer.Option(..., help="default, or invariant (vLLM's batch-invariant mode)."),
    base_url: str = typer.Option(..., help="The server's OpenAI-compatible base URL."),
    out: Path = typer.Option(..., help="Directory for run.json, records.jsonl, result.json."),
    run_id: str = typer.Option(..., help="The run's name."),
    served_model: str = typer.Option("smallprint-2b"),
    timeout_s: float = typer.Option(120.0, help="A request past this is a failed answer."),
    environment: str = typer.Option("development", help="'measured' only inside a session."),
    data_dir: Path = typer.Option(Path("data")),
    upload: str | None = typer.Option(None, help="s3://bucket/prefix for the run's files."),
    engine: str | None = typer.Option(
        None, help="An engine-table run (ballast/engines.py): vllm, triton or trtllm."
    ),
) -> None:
    """Every test filing once, closed loop: the reference run and the same-answers runs."""
    from ballast.replay.run import closed

    result = closed(
        run_id=run_id,
        concurrency=concurrency,
        kernels=kernels,
        base_url=base_url,
        served_model=served_model,
        out_dir=out,
        data_dir=data_dir,
        timeout_s=timeout_s,
        environment=environment,
        engine=engine,
    )
    if upload is not None:
        from ballast.replay.upload import upload_run

        for key in upload_run(out, upload, run_id):
            typer.echo(f"uploaded {key}")
    span = max((r.done_s for r in result.records), default=0.0)
    typer.echo(
        f"{run_id}: {len(result.records)} requests, {result.failed} failed, "
        f"{len(result.records) / span if span else 0:.2f} requests a second, "
        f"peak in flight {result.peak_in_flight}"
    )


session_app = typer.Typer(
    no_args_is_help=True, help="The session lock and the budget refusal (ballast/session.py)."
)
teardown_app = typer.Typer(no_args_is_help=True, help="What is left in AWS, and the reaper.")
app.add_typer(session_app, name="session")
app.add_typer(teardown_app, name="teardown")


def _env(name: str) -> str:
    """A bucket name from the environment; set by the workflows from repository variables."""
    import os

    value = os.environ.get(name, "")
    if not value:
        raise typer.BadParameter(f"{name} is not set (docs/deploy.md, step 2)")
    return value


def _store() -> session_mod.S3LockStore:
    import boto3

    return session_mod.S3LockStore(
        bucket=_env("BALLAST_STATE_BUCKET"), client=boto3.client("s3", region_name="us-east-1")
    )


def _regions() -> list[session_mod.Clients]:
    return [session_mod.clients_for(r) for r in session_mod.REGIONS]


def _github_output(**values: str) -> None:
    """Hand values to later workflow steps when running in GitHub Actions."""
    import os

    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            for k, v in values.items():
                fh.write(f"{k}={v}\n")


@session_app.command("spend")
def session_spend_cmd(
    since: str = typer.Option("2026-11-01", help="First day counted, ISO date."),
    out: Path | None = typer.Option(None, help="Also write the report here as JSON."),
) -> None:
    """What the project has cost so far, from Cost Explorer: tagged, and what the tag missed."""
    import boto3

    report = session_mod.spend_report(
        boto3.client("ce", region_name="us-east-1"),
        dt.date.fromisoformat(since),
        dt.datetime.now(dt.UTC).date(),
    )
    text = json.dumps(report, indent=2)
    if out is not None:
        out.write_text(text + "\n", encoding="utf-8")
    typer.echo(text)


@session_app.command("open")
def session_open_cmd(
    estimate_usd: float = typer.Option(..., help="What this session is expected to cost."),
    purpose: str = typer.Option(..., help="One line, kept in the lock."),
    hours: float = typer.Option(session_mod.LOCK_HOURS, help="Lock lifetime, at most six."),
) -> None:
    """Refuse if a session is live or the cap would be passed; otherwise write the lock."""
    import boto3

    spend = session_mod.CostExplorerSpend(boto3.client("ce", region_name="us-east-1"))
    try:
        lock = session_mod.open_session(
            _store(),
            spend,
            estimate_usd=estimate_usd,
            purpose=purpose,
            now=dt.datetime.now(dt.UTC),
            hours=hours,
        )
    except session_mod.SessionRefused as exc:
        typer.echo(f"REFUSED: {exc}", err=True)
        raise typer.Exit(2) from exc
    _github_output(session_id=lock.session_id, expires_at=lock.expires_at.isoformat())
    typer.echo(lock.model_dump_json(indent=2))


@session_app.command("close")
def session_close_cmd() -> None:
    """After `terraform destroy`: run the check and drop the lock only if nothing hourly is left."""
    try:
        result = session_mod.close_session(
            _store(),
            _regions(),
            results_bucket=_env("BALLAST_RESULTS_BUCKET"),
            state_bucket=_env("BALLAST_STATE_BUCKET"),
        )
    except session_mod.TeardownFailed as exc:
        typer.echo(f"FAILED: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo(session_mod.describe(result))


@session_app.command("show")
def session_show_cmd() -> None:
    """Print the current lock, if any."""
    lock = _store().get()
    typer.echo(lock.model_dump_json(indent=2) if lock else "no lock")


@teardown_app.command("check")
def teardown_check_cmd(
    final: bool = typer.Option(False, help="Project end: kept resources fail the check too."),
) -> None:
    """List every resource the project has in AWS; exit 1 if any that must not be is left."""
    result = session_mod.check(
        _regions(),
        final=final,
        results_bucket=_env("BALLAST_RESULTS_BUCKET"),
        state_bucket=_env("BALLAST_STATE_BUCKET"),
    )
    typer.echo(session_mod.describe(result))
    if not result.clean:
        raise typer.Exit(1)


@teardown_app.command("watchdog")
def teardown_watchdog_cmd() -> None:
    """The hourly job: reap everything hourly unless a live lock says a session is running."""
    result = session_mod.watchdog(_store(), _regions(), now=dt.datetime.now(dt.UTC))
    if result.skipped_live_lock and result.lock is not None:
        typer.echo(f"session {result.lock.session_id} is live until {result.lock.expires_at}")
        return
    for x in result.reaped:
        typer.echo(f"reaped {x.service} {x.id} ({x.region})")
    typer.echo(f"{len(result.reaped)} reaped")


@teardown_app.command("sweep")
def teardown_sweep_cmd() -> None:
    """Delete what blocks `terraform destroy`: idle network interfaces left in the project's
    VPCs, and instance profiles Karpenter left holding its node role."""
    import boto3

    swept = session_mod.sweep(_regions()) + session_mod.sweep_profiles(boto3.client("iam"))
    for x in swept:
        typer.echo(f"swept {x.service} {x.id} ({x.region}) {x.detail}")


scaler_app = typer.Typer(no_args_is_help=True, help="The scaler freeze (ballast/scaler.py).")
app.add_typer(scaler_app, name="scaler")


@scaler_app.command("seal")
def scaler_seal_cmd(
    basis: str = typer.Option(..., help="One line: what the thresholds were tuned on."),
) -> None:
    """Freeze the chart's current scaler thresholds into seal/scaler.json. Once."""
    from ballast import scaler

    out = scaler.seal(scaler.thresholds(), sealed_on=dt.date.today(), basis=basis)
    typer.echo(json.dumps(out, indent=2, sort_keys=True))


@scaler_app.command("tune")
def scaler_tune_cmd(
    startup: list[float] = typer.Option(
        [300.0, 1020.0], help="Cold starts to simulate, s; the rule picks at the slowest."
    ),
    out: Path = typer.Option(Path("tune/search.json")),
) -> None:
    """Search the thresholds in simulation over the tuning hours (ballast/tune/search.py)."""
    from ballast.tune import search

    hours = search.tuning_arrivals(TUNE, TUNE.with_name("arrivals.npz"))
    result = search.search(hours, startup)
    search.write(result, out)
    typer.echo(f"{out}: chosen {result['chosen']}")


@scaler_app.command("check")
def scaler_check_cmd() -> None:
    """Fail if the chart's scaler differs from the seal."""
    from ballast import scaler

    if not scaler.SEALED.exists():
        typer.echo("scaler not frozen yet (PLAN.md 2.6): nothing to check")
        return
    scaler.check()
    typer.echo("chart scaler equals the seal")


@app.command("amendments")
def amendments_cmd(
    revs: str = typer.Argument(..., help="A git range, e.g. origin/main..HEAD."),
) -> None:
    """Fail if any commit in the range changes a sealed file without changing PLAN.md."""
    import subprocess

    from ballast import scaler

    shas = subprocess.run(
        ["git", "rev-list", revs], check=True, capture_output=True, text=True
    ).stdout.split()
    commits = []
    for sha in shas:
        files = subprocess.run(
            # Adding a sealed file is the freeze itself; changing or removing one amends.
            ["git", "show", "--name-only", "--diff-filter=MDRT", "--format=", sha],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
        commits.append((sha, files))
    bad = scaler.unamended(commits)
    if bad:
        typer.echo(
            "these commits change a sealed file without amending PLAN.md: " + ", ".join(bad),
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(f"{len(shas)} commits checked; every change to a sealed file amends the plan")


def main() -> None:
    app()


coldstart_app = typer.Typer(no_args_is_help=True, help="Cold starts (ballast/coldstart).")
app.add_typer(coldstart_app, name="coldstart")


@coldstart_app.command("fetch")
def coldstart_fetch_cmd(
    source: str = typer.Option(..., help="hub, s3 or disk"),
    dest: Path = typer.Option(Path("/weights")),
    repo: str = typer.Option(""),
    revision: str = typer.Option(""),
    s3_uri: str = typer.Option(""),
) -> None:
    """Put the weights in `dest` (the server pod's init container, one per arm)."""
    from ballast.coldstart import fetch

    if source == "hub":
        got = fetch.hub(repo, revision, dest)
    elif source == "s3":
        got = fetch.s3(s3_uri, dest)
    elif source == "disk":
        got = fetch.disk(dest)
    else:
        raise typer.BadParameter(f"source must be hub, s3 or disk, got {source!r}")
    typer.echo(got.line())


@coldstart_app.command("run")
def coldstart_run_cmd(
    arm: str = typer.Option(..., help="hub, s3, snapshot or baked"),
    deployment: str = typer.Option(...),
    pool: str = typer.Option(..., help="The arm's Karpenter node pool"),
    n: int = typer.Option(5, min=1),
    namespace: str = typer.Option("ballast"),
    served_model: str = typer.Option("smallprint-2b"),
    data_dir: Path = typer.Option(Path("data")),
    out: Path = typer.Option(Path("coldstart")),
) -> None:
    """`n` cold starts of one arm, each recorded as a bundle in `out`."""
    from smallprint.prompts import PromptStyle, build_prompt

    from ballast.coldstart import run as cs_run
    from ballast.requests.filings import fetch_items, test_filings

    # The first test filing, the same for every start and every arm.
    filing = test_filings(fetch_items(data_dir))[0].item
    prompt = build_prompt(PromptStyle.ZERO_SHOT)
    body = json.dumps(
        {
            "model": served_model,
            "messages": [
                {"role": "system", "content": prompt.system},
                *prompt.messages(filing.text),
            ],
            "max_tokens": 1024,
            "temperature": 0.0,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
    )
    out.mkdir(parents=True, exist_ok=True)
    (out / "probe-request.json").write_text(
        json.dumps({"filing_id": filing.item_id, "body": json.loads(body)}, indent=1),
        encoding="utf-8",
    )
    target = cs_run.Arm(name=arm, namespace=namespace, deployment=deployment, pool=pool)
    cs_run.run(cs_run.kubectl, target, body, n, out)


@coldstart_app.command("table")
def coldstart_table_cmd(bundles: Path = typer.Argument(..., help="A directory of bundles")) -> None:
    """Median and 95% bootstrap interval of each interval, per arm; failed starts counted."""
    from ballast.coldstart import timeline

    rows: dict[str, list[timeline.Timeline]] = {}
    failed: dict[str, list[str]] = {}
    for path in sorted(bundles.glob("*-[0-9]*.json")):
        b = json.loads(path.read_text(encoding="utf-8"))
        if "failed" in b:
            failed.setdefault(b["arm"], []).append(b["failed"])
            continue
        rows.setdefault(b["arm"], []).append(timeline.build(b))
    for arm in sorted(set(rows) | set(failed)):
        ts = rows.get(arm, [])
        kinds = sorted({f"{t.capacity_type} {t.instance_type}" for t in ts})
        typer.echo(f"{arm}: {len(ts)} started, {len(failed.get(arm, []))} failed; {kinds}")
        for f in failed.get(arm, []):
            typer.echo(f"  failed: {f}")
        for name in timeline.INTERVALS:
            if ts:
                med, lo, hi = timeline.median_ci([getattr(t, name) for t in ts])
                typer.echo(f"  {name:14} {med:8.1f} s  [{lo:.1f}, {hi:.1f}]")


@coldstart_app.command("extract")
def coldstart_extract_cmd(
    bundles: list[Path] = typer.Argument(..., help="Directories of bundles"),
    out: Path = typer.Option(Path("results/coldstart.jsonl"), help="The committed records"),
) -> None:
    """Reduce bundles to the records the README's table is made from (ballast/report.py)."""
    from ballast import report

    paths = [p for d in bundles for p in sorted(d.glob("*-[0-9]*.json"))]
    records = report.coldstart_extract(paths)
    report.write_records(out, records)
    typer.echo(f"{len(records)} starts -> {out}")


cost_app = typer.Typer(no_args_is_help=True, help="What a replay window cost (ballast/cost.py).")
app.add_typer(cost_app, name="cost")


@cost_app.command("prices")
def cost_prices_cmd(
    since: str = typer.Option(..., help="Spot history from this UTC time, ISO."),
    out: Path = typer.Option(..., help="The dated price file to write."),
) -> None:
    """Read the dated price file from AWS: on-demand list prices and the spot history."""
    import boto3

    region = _env("AWS_REGION")
    prices = cost_mod.read_prices(
        boto3.client("pricing", region_name="us-east-1"),
        boto3.client("ec2", region_name=region),
        region=region,
        since=dt.datetime.fromisoformat(since),
        today=dt.datetime.now(dt.UTC).date(),
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(prices.model_dump_json(indent=2) + "\n", encoding="utf-8")
    typer.echo(f"{len(prices.spot)} spot points, on demand {prices.on_demand} -> {out}")


@app.command("extract")
def extract_cmd(
    runs: list[Path] = typer.Argument(..., help="Measured replay or closed-run directories"),
    prices: Path | None = typer.Option(None, help="The dated price file, for replays"),
    data_dir: Path = typer.Option(Path("data"), help="Where 06's filings are cached"),
    results: Path = typer.Option(Path("results"), help="The committed records"),
) -> None:
    """Grade measured runs into the records the README is made from: a replay, costed, into
    results/replays/; a closed run into results/closed/."""
    from ballast import answers, headline
    from ballast.requests.filings import fetch_items, test_filings

    items = test_filings(fetch_items(data_dir / "filings"))
    for run in runs:
        if json.loads((run / "run.json").read_text(encoding="utf-8")).get("kind") == "closed":
            rec = answers.extract(run, items)
            path = answers.write(rec, results / "closed")
            right = sum(row[1] for row in rec["rows"])
            typer.echo(f"{rec['run_id']}: {rec['failed']} failed, {right} right -> {path}")
            continue
        if prices is None:
            raise typer.BadParameter("a replay is costed: give --prices")
        price_file = cost_mod.Prices.model_validate_json(prices.read_text(encoding="utf-8"))
        rec = headline.extract(run, price_file, items)
        path = headline.write(rec, results / "replays")
        correct = sum(o[2] for o in rec["outcomes"])
        typer.echo(
            f"{rec['run_id']}: {rec['requests']} requests, {rec['failed']} failed, "
            f"{correct} correct, US${rec['cost']['usd']:.2f} -> {path}"
        )


@app.command("gate-export")
def gate_export(
    out: Path = typer.Option(..., help="Where to write the spec and the side files"),
    results: Path = typer.Option(Path("results"), help="The committed records"),
) -> None:
    """Write what the 03 gate reads: its spec, the unloaded reference and a file per row
    (ballast/gate.py; tools/gate.sh runs the gate over them)."""
    from ballast import answers, gate, headline

    closed = answers.read_all(results / "closed")
    for path in gate.export(out, closed, headline.read_all(results / "replays")):
        typer.echo(path.name)


@app.command("report")
def report_cmd(
    readme: Path = typer.Option(Path("README.md"), help="The README to fill"),
    results: Path = typer.Option(Path("results"), help="The committed records"),
) -> None:
    """Fill the README's result tables from results/ (never by hand)."""
    from ballast import report

    text = readme.read_text(encoding="utf-8")
    cold = results / "coldstart.jsonl"
    if cold.is_file():
        text = report.fill(text, "coldstart", report.coldstart_table(report.read_records(cold)))
        typer.echo(f"coldstart: {cold}")
    reclaims = results / "reclaim.jsonl"
    if reclaims.is_file():
        from ballast.reclaim import schedule

        body = report.reclaim_table(report.read_records(reclaims), schedule.read())
        text = report.fill(text, "reclaim", body)
        typer.echo(f"reclaim: {reclaims}")
    replays = results / "replays"
    if any(replays.glob("*.json")):
        from ballast import breakeven, headline

        measured = headline.read_all(replays)
        decided = {}
        if any((results / "closed").glob("*.json")):
            from ballast import answers, gate

            unloaded = answers.read_all(results / "closed")
            ledger = gate.read_ledger(results / "gate" / "ledger.jsonl")
            decided = gate.cells(unloaded, measured, ledger)
        text = report.fill(text, "headline", headline.table(measured, gates=decided))
        typer.echo(f"headline: {replays}")
        text = report.fill(text, "breakeven", breakeven.table(measured))
        typer.echo(f"breakeven: {replays}")
    closed = results / "closed"
    if any(closed.glob("*.json")):
        from ballast import answers, headline

        body = answers.table(answers.read_all(closed), headline.read_all(replays))
        text = report.fill(text, "answers", body)
        typer.echo(f"answers: {closed}")
    if any((results / "engines").glob("*.json")):
        from ballast import engines

        text = report.fill(text, "engines", engines.table(engines.read_all(results / "engines")))
        typer.echo(f"engines: {results / 'engines'}")
    if any((results / "scorers").glob("*.json")):
        from ballast.scorers import bench

        runs = [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((results / "scorers").glob("*.json"))
        ]
        text = report.fill(text, "scorers", bench.table(runs))
        typer.echo(f"scorers: {results / 'scorers'}")
    readme.write_text(text, encoding="utf-8")


@app.command("site")
def site_cmd(repo: Path = typer.Option(Path("."), help="The repository's root")) -> None:
    """Build the results site into site/out/ from the README's tables and results/."""
    from ballast import site

    commit = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    built = dt.datetime.now(dt.UTC).date().isoformat()
    typer.echo(str(site.build(repo, commit or "dev", built)))


@app.command("extract-single")
def extract_single_cmd(
    runs: list[Path] = typer.Argument(..., help="Engine and scorer run directories"),
    prices: Path = typer.Option(..., help="The run day's price file (prices/<date>.json)"),
    results: Path = typer.Option(Path("results")),
    data_dir: Path = typer.Option(Path("data")),
) -> None:
    """Reduce engine runs to results/engines/ and scorer runs to results/scorers/."""
    from ballast import engines
    from ballast.requests.filings import fetch_items, test_filings
    from ballast.scorers import bench

    price_file = cost_mod.Prices.model_validate_json(prices.read_text(encoding="utf-8"))
    items = test_filings(fetch_items(data_dir / "filings"))
    for run in runs:
        scorers = run / "scorers.json"
        if scorers.is_file():
            record = bench.price(json.loads(scorers.read_text(encoding="utf-8")), price_file)
            path = engines.write(record, results / "scorers")
        else:
            path = engines.write(engines.extract(run, price_file, items), results / "engines")
        typer.echo(str(path))


scorers_app = typer.Typer(no_args_is_help=True, help="The tree scorers (ballast/scorers).")
app.add_typer(scorers_app, name="scorers")
SCORER_CACHE = Path("data/scorers")


@scorers_app.command("repository")
def scorers_repository_cmd(
    out: Path = typer.Argument(..., help="Triton's model repository, written here"),
    cache: Path = typer.Option(SCORER_CACHE),
    devices: str = typer.Option("cpu,gpu"),
    max_batch: int = typer.Option(1 << 18),
) -> None:
    """Both scorers as Triton FIL models, one per device."""
    from ballast.scorers import models

    for name in models.write_repository(out, cache, tuple(devices.split(",")), max_batch):
        typer.echo(name)


@scorers_app.command("bench")
def scorers_bench_cmd(
    arms: str = typer.Option(
        "onnxruntime", help="Comma-separated: onnxruntime, triton-cpu, triton-gpu"
    ),
    run_id: str = typer.Option(...),
    instance_type: str = typer.Option(..., help="The machine this runs on"),
    out: Path = typer.Option(..., help="Directory for the run's JSON"),
    environment: str = typer.Option("development", help="'measured' only inside a session."),
    triton_url: str = typer.Option("http://localhost:8000"),
    cache: Path = typer.Option(SCORER_CACHE),
    seconds: float = typer.Option(10.0, help="Timed seconds per model, arm and batch size"),
    upload: str | None = typer.Option(None, help="s3://bucket/prefix for the run's file."),
) -> None:
    """Time the tree scorers at each batch size."""
    from ballast.scorers import bench

    wanted = arms.split(",")
    if unknown := set(wanted) - set(bench.ARMS):
        raise typer.BadParameter(f"unknown arms {sorted(unknown)}")
    record = bench.run(
        wanted,
        run_id=run_id,
        instance_type=instance_type,
        environment=environment,
        cache=cache,
        triton_url=triton_url,
        seconds=seconds,
    )
    out.mkdir(parents=True, exist_ok=True)
    path = out / "scorers.json"
    path.write_text(json.dumps(record, separators=(",", ":")) + "\n", encoding="utf-8")
    for c in record["cells"]:
        mid = c["blocks"][len(c["blocks"]) // 2]
        typer.echo(
            f"{c['scorer']} {c['arm']} batch {c['batch']}: p50 {mid['p50_ms']} ms, "
            f"p99 {mid['p99_ms']} ms, {mid['per_s']:,.0f} a second, "
            f"largest score difference {c['max_difference']:.1e}"
        )
    if upload is not None:
        from ballast.replay.upload import upload_run

        for key in upload_run(out, upload, run_id, names=("scorers.json",)):
            typer.echo(f"uploaded {key}")


reclaim_app = typer.Typer(no_args_is_help=True, help="The spot reclaim runs (ballast/reclaim).")
app.add_typer(reclaim_app, name="reclaim")


@reclaim_app.command("seal")
def reclaim_seal_cmd(
    window: str = typer.Option("ramp"),
    p: float = typer.Option(0.03),
    replay_seed: int = typer.Option(20261107),
    notice_at_s: float = typer.Option(1200.0),
    compare_s: float = typer.Option(900.0),
    order_seed: int = typer.Option(20261204),
    runs_per_arm: int = typer.Option(2),
) -> None:
    """Seal the reclaim schedule, once, before the first reclaim run (PLAN.md 2.9)."""
    from ballast.reclaim import schedule

    out = schedule.seal(
        sealed_on=dt.datetime.now(dt.UTC).date(),
        window=window,
        p=p,
        replay_seed=replay_seed,
        notice_at_s=notice_at_s,
        compare_s=compare_s,
        order_seed=order_seed,
        runs_per_arm=runs_per_arm,
    )
    typer.echo(json.dumps(out, indent=2))


@reclaim_app.command("arms")
def reclaim_arms_cmd(
    session: int = typer.Option(..., help="Reclaim session, 1-based"),
    part: int = typer.Option(0, help="0: all four; 1 or 2: the first or second two"),
    rerun: str = typer.Option("", help="Comma list of arms to run again; overrides --part"),
) -> None:
    """The session's arms in their sealed order, as a JSON list (the workflow's matrix)."""
    from ballast.reclaim import schedule

    if rerun:
        arms = [a.strip() for a in rerun.split(",") if a.strip()]
        typer.echo(json.dumps(schedule.rerun_arms(session, arms)))
    else:
        typer.echo(json.dumps(schedule.session_arms(session, part=part)))


@reclaim_app.command("show")
def reclaim_show_cmd(key: str = typer.Argument(..., help="A field of seal/reclaim.json")) -> None:
    """One sealed value, checked against the digest."""
    from ballast.reclaim import schedule

    typer.echo(schedule.read()[key])


@reclaim_app.command("watch")
def reclaim_watch_cmd(
    out: Path = typer.Option(...),
    stop: Path = typer.Option(..., help="Stop when this file exists"),
    namespace: str = typer.Option("ballast"),
    deployment: str = typer.Option("ballast-server"),
) -> None:
    """Sample the ready replicas and the GPU nodes every 5 s until the stop file appears."""
    from ballast.coldstart import run as cs_run
    from ballast.reclaim import watch

    n = watch.watch(cs_run.kubectl, namespace=namespace, deployment=deployment, out=out, stop=stop)
    typer.echo(f"{n} samples -> {out}")


@reclaim_app.command("kill")
def reclaim_kill_cmd(
    at_unix: float = typer.Option(..., help="When to send the notice (wall clock)"),
    role_arn: str = typer.Option(..., help="The session's ballast-fis role"),
    run_id: str = typer.Option(...),
    out: Path = typer.Option(...),
    namespace: str = typer.Option("ballast"),
) -> None:
    """At the sealed moment, pick the node by the sealed rule and send it the spot notice."""
    import time

    import boto3

    from ballast.coldstart import run as cs_run
    from ballast.reclaim import kill

    wait = at_unix - time.time()
    if wait > 0:
        time.sleep(wait)
    picked = time.time()
    nodes = json.loads(cs_run.kubectl(["get", "nodes", "-o", "json"]))["items"]
    pods = json.loads(
        cs_run.kubectl(["-n", namespace, "get", "pods", "-l", "ballast.dev/role", "-o", "json"])
    )["items"]
    node = kill.target(nodes, pods)
    record: dict[str, Any] = {"run_id": run_id, "planned_unix": at_unix, "picked_unix": picked}
    if node is None:
        record["skipped"] = "no ready spot node holding a scaled replica at the sealed moment"
    else:
        iid = kill.instance_id(node)
        session = boto3.session.Session()
        account = session.client("sts").get_caller_identity()["Account"]
        arn = f"arn:aws:ec2:{session.region_name}:{account}:instance/{iid}"
        record.update(
            node=node["metadata"]["name"],
            instance_id=iid,
            zone=node["metadata"]["labels"].get("topology.kubernetes.io/zone"),
        )
        try:
            exp = kill.interrupt(
                session.client("fis"), role_arn=role_arn, instance_arn=arn, run_id=run_id
            )
        except Exception as exc:
            # The run is still kept: kill.json says the notice was never sent, and why.
            record["failed"] = f"{type(exc).__name__}: {exc}"
            out.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
            raise
        record.update(
            experiment_id=exp.get("id"),
            experiment_status=exp.get("state", {}).get("status"),
            experiment_reason=exp.get("state", {}).get("reason"),
            notice_unix=kill.notice_unix(exp),
        )
    out.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
    typer.echo(json.dumps(record, default=str))


@reclaim_app.command("instances")
def reclaim_instances_cmd(
    samples: Path = typer.Option(..., help="The run's capacity.jsonl"),
    out: Path = typer.Option(...),
) -> None:
    """How each GPU instance seen during the run ended, as EC2 recorded it."""
    import boto3

    seen = sorted(
        {
            n["instance"]
            for line in samples.read_text(encoding="utf-8").splitlines()
            if line
            for n in json.loads(line).get("nodes", [])
            if str(n.get("instance", "")).startswith("i-")
        }
    )
    ec2 = boto3.client("ec2")
    ends: dict[str, str] = {}
    for i in range(0, len(seen), 100):
        for res in ec2.describe_instances(InstanceIds=seen[i : i + 100])["Reservations"]:
            for inst in res["Instances"]:
                ends[inst["InstanceId"]] = (
                    inst.get("StateReason", {}).get("Code") or inst["State"]["Name"]
                )
    out.write_text(json.dumps(ends, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    typer.echo(json.dumps(ends))


@reclaim_app.command("extract")
def reclaim_extract_cmd(
    runs: list[Path] = typer.Argument(..., help="Directories holding reclaim-<run>-<arm> bundles"),
    out: Path = typer.Option(Path("results/reclaim.jsonl"), help="The committed records"),
) -> None:
    """Reduce reclaim bundles to the records the README's table is made from (ballast/report.py)."""
    from ballast import report
    from ballast.reclaim import schedule

    dirs = [p for d in runs for p in sorted(d.glob("reclaim-[0-9]*-*")) if p.is_dir()]
    records = report.reclaim_extract(dirs, span_s=float(schedule.read()["compare_s"]))
    report.write_records(out, records)
    n = sum(1 for r in records if r["reclaim"])
    typer.echo(f"{len(records)} runs, {n} reclaims -> {out}")


@reclaim_app.command("summary")
def reclaim_summary_cmd(run: Path = typer.Argument(..., help="A reclaim run's directory")) -> None:
    """The run's recovery (ballast/reclaim/recovery.py), printed and written to recovery.json."""
    from ballast.reclaim import recovery, schedule

    rec = recovery.load(run, span_s=float(schedule.read()["compare_s"]))
    text = json.dumps(asdict(rec), indent=2)
    (run / "recovery.json").write_text(text + "\n", encoding="utf-8")
    typer.echo(text)
