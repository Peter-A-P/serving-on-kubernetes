"""One replay, end to end: sealed window, thinning, filings, gateway, open loop, records on disk.

The gateway configuration is written for the run rather than kept in the repository, because
its one variable part is the server's address, which is a Service inside the cluster in a
measured session and a port-forward on the laptop in development. Retries are off and the
client checks that before it sends anything.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from pathlib import Path

import numpy as np
from boundary import ChatRequest, Gateway
from boundary.config import load_config
from pydantic import BaseModel, ConfigDict
from smallprint.prompts import PromptStyle, build_prompt

from ballast import engines
from ballast.replay import schedule as schedule_mod
from ballast.replay.client import (
    ReplayResult,
    Scheduled,
    closed_loop,
    open_loop,
    refuse_retries,
    replay_transport,
)
from ballast.requests.filings import fetch_items, test_filings
from ballast.trace import extract as trace_extract
from ballast.trace import fetch as trace_fetch
from ballast.trace import windows as trace_windows
from ballast.trace.mapping import FilingSet
from ballast.trace.thin import shape

PROJECT = "serving-on-kubernetes"
PROVIDER = "served"
#: The seal, relative to the working directory as everywhere (the repository, or /app in the image).
SEAL = Path("seal/windows.json")


def write_gateway_config(directory: Path, base_url: str, timeout_s: float) -> Path:
    """A boundary.yaml with one self-hosted provider and retries off.

    The gateway's read timeout is set to the replay's own: at the gateway's default of 120 s
    a request still queued at the server is cut off by the client at 120 s whatever the
    replay's timeout says (found on the laptop, 2026-11-07, all 48 remaining failures of an
    overloaded mock replay at exactly 120.0 s)."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "caps.yaml").write_text(
        "version: 1\n"
        "portfolio_monthly_usd: 400\n"
        "projects:\n"
        f"  {PROJECT}:\n"
        # Self-hosted calls carry no vendor price; the cluster's cost is counted from billed
        # resources (ballast/cost), so this cap only has to exist.
        "    monthly_usd: 1\n"
    )
    path = directory / "boundary.yaml"
    path.write_text(
        "version: 1\n"
        "prices: builtin\n"
        "caps: caps.yaml\n"
        "providers:\n"
        f"  {PROVIDER}:\n"
        "    kind: openai_compat\n"
        f"    base_url: {base_url}\n"
        "    self_hosted: true\n"
        "routes: {}\n"
        "ledger:\n"
        f"  path: {(directory / 'ledger.sqlite').as_posix()}\n"
        "cache:\n"
        "  enabled: false\n"
        "retry:\n"
        "  max_attempts: 1\n"
        "defaults:\n"
        "  timeouts:\n"
        "    connect_s: 10\n"
        f"    read_s: {timeout_s}\n"
    )
    return path


class RunHeader(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    configuration: str
    window: str
    window_start_utc: str
    p: float
    seed: int
    requests: int
    served_model: str
    base_url: str
    seal_digest: str
    shape: dict[str, float | int]
    #: Set to "development" for anything run off a measured session; the report refuses it.
    environment: str


def replay(
    *,
    run_id: str,
    configuration: str,
    window_name: str,
    p: float,
    seed: int,
    base_url: str,
    served_model: str,
    out_dir: Path,
    data_dir: Path,
    sealed_path: Path,
    timeout_s: float,
    environment: str,
    limit_s: float | None = None,
    arrivals_path: Path | None = None,
) -> ReplayResult:
    sealed = trace_windows.read(sealed_path)
    source = trace_fetch.SOURCES[sealed.source]
    sealed = trace_windows.read(sealed_path, source_sha256=source.sha256)
    window = sealed.window(window_name)
    if sealed_path.resolve() != SEAL.resolve():
        # Tuning hours (tune/windows.json): development only, and never a sealed hour.
        if environment == "measured":
            raise ValueError("a measured replay uses the sealed windows, not the tuning hours")
        trace_windows.refuse_sealed([window], trace_windows.read(SEAL))
    if arrivals_path is not None:
        # Inside the cluster: the committed extract of the sealed windows (ballast/trace/extract).
        arrivals = trace_extract.read(arrivals_path, sealed)
    else:
        arrivals = trace_fetch.load(sealed.source, data_dir / "trace")
    items = test_filings(fetch_items(data_dir / "filings"))
    by_id = {i.item.item_id: i for i in items}
    plan = schedule_mod.build(arrivals, window, p=p, seed=seed, filings=FilingSet(list(by_id)))
    if limit_s is not None:
        # Development only: a few minutes of the window, so the chart can be watched.
        plan = [s for s in plan if s.offset_s < limit_s]
    report = None
    if limit_s is None:
        t = arrivals.between(window.start_us, window.end_us).seconds(window.start_us)
        report = shape(t, np.array([s.offset_s for s in plan], dtype=np.float64), p)

    prompt = build_prompt(PromptStyle.ZERO_SHOT)

    def build(item: Scheduled) -> ChatRequest:
        filing = by_id[item.filing_id].item
        return ChatRequest(
            model=f"{PROVIDER}/{served_model}",
            messages=prompt.messages(filing.text),
            system=prompt.system,
            max_tokens=1024,
            temperature=0.0,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    cfg = write_gateway_config(out_dir / "gateway", base_url, timeout_s)
    config = load_config(cfg)
    refuse_retries(config)
    gateway = Gateway(config, project=PROJECT, transport=replay_transport(config))
    header = RunHeader(
        run_id=run_id,
        configuration=configuration,
        window=window.name,
        window_start_utc=window.start_utc,
        p=p,
        seed=seed,
        requests=len(plan),
        served_model=served_model,
        base_url=base_url,
        seal_digest=sealed.digest,
        shape=asdict(report) if report is not None else {},
        environment=environment,
    )
    (out_dir / "run.json").write_text(header.model_dump_json(indent=2) + "\n")
    result = asyncio.run(
        open_loop(
            gateway,
            plan,
            build,
            run_id=run_id,
            purpose=f"replay:{configuration}:{window.name}",
            timeout_s=timeout_s,
        )
    )
    with (out_dir / "records.jsonl").open("w", encoding="utf-8") as fh:
        for record in result.records:
            fh.write(record.model_dump_json() + "\n")
    summary = result.model_dump(exclude={"records"})
    summary["failed"] = result.failed
    (out_dir / "result.json").write_text(json.dumps(summary, indent=2) + "\n")
    return result


class ClosedHeader(BaseModel):
    """A closed-loop run over all 705 filings: the unloaded reference (one at a time) or a
    same-answers run at a fixed concurrency (PLAN.md 2.5)."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    kind: str = "closed"
    concurrency: int
    #: "default" or "invariant" (vLLM's batch-invariant mode), as the server was started.
    kernels: str
    #: Set, with kind "engine", for a run of the engine table (ballast/engines.py).
    engine: str | None = None
    requests: int
    served_model: str
    base_url: str
    environment: str


def closed(
    *,
    run_id: str,
    concurrency: int,
    kernels: str,
    base_url: str,
    served_model: str,
    out_dir: Path,
    data_dir: Path,
    timeout_s: float,
    environment: str,
    engine: str | None = None,
) -> ReplayResult:
    """Every test filing once, in file order, `concurrency` at a time. With `engine`, a run of
    the engine table: that level's filings, after the prompt check."""
    if kernels not in ("default", "invariant"):
        raise ValueError(f"kernels is default or invariant, got {kernels!r}")
    items = test_filings(fetch_items(data_dir / "filings"))
    by_id = {i.item.item_id: i for i in items}
    plan = [
        Scheduled(request_id=f"f{n:03d}", offset_s=0.0, arrival_us=0, filing_id=i.item.item_id)
        for n, i in enumerate(items)
    ]
    if engine is not None:
        plan = engines.filings_for(plan, concurrency)
    prompt = build_prompt(PromptStyle.ZERO_SHOT)

    def build(item: Scheduled) -> ChatRequest:
        filing = by_id[item.filing_id].item
        return ChatRequest(
            model=f"{PROVIDER}/{served_model}",
            messages=prompt.messages(filing.text),
            system=prompt.system,
            max_tokens=1024,
            temperature=0.0,
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    config = load_config(write_gateway_config(out_dir / "gateway", base_url, timeout_s))
    refuse_retries(config)
    gateway = Gateway(config, project=PROJECT, transport=replay_transport(config))
    header = ClosedHeader(
        run_id=run_id,
        kind="closed" if engine is None else "engine",
        concurrency=concurrency,
        kernels=kernels,
        engine=engine,
        requests=len(plan),
        served_model=served_model,
        base_url=base_url,
        environment=environment,
    )
    (out_dir / "run.json").write_text(header.model_dump_json(indent=2) + "\n")

    async def go() -> ReplayResult:
        if engine is not None:
            first = Scheduled(
                request_id="check", offset_s=0.0, arrival_us=0, filing_id=engines.PROMPT_FILING
            )
            engines.check_prompt(
                await gateway.achat_stream(build(first), purpose="engine:check", run_id=run_id)
            )
        return await closed_loop(
            gateway,
            plan,
            build,
            concurrency=concurrency,
            run_id=run_id,
            purpose=f"closed:{engine or kernels}:{concurrency}",
            timeout_s=timeout_s,
        )

    result = asyncio.run(go())
    with (out_dir / "records.jsonl").open("w", encoding="utf-8") as fh:
        for record in result.records:
            fh.write(record.model_dump_json() + "\n")
    summary = result.model_dump(exclude={"records"})
    summary["failed"] = result.failed
    (out_dir / "result.json").write_text(json.dumps(summary, indent=2) + "\n")
    return result
