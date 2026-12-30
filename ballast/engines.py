"""The engine table (PLAN.md 2.12): vLLM, Triton with vLLM inside, and TensorRT-LLM on one L4.

Each engine serves the same weights to 06's closed loop (`ballast closed --engine`) at five
concurrencies. The question is how many requests a second the card answers *inside the latency
target*, so the levels sit where that is decided: on the L4, vLLM alone is inside it for 97% of
requests at one in flight and 1% at eight (the same-answers runs of 2026-12-25). Sixty-four is
there for the most each engine can push through with nobody waiting on it.

**Parts.** Levels up to eight answer a third of the filings each, so an engine takes about forty
minutes rather than two hours. The thirds are fixed and contiguous, and every engine answers
the same filings at the same level, which is what makes the comparison paired. In the order the
levels run, a third comes back only after the other two, about 1.6 million prompt tokens, so no
run is served its prompts from a cache the run before it filled (the filing the prompt check asks
about excepted: one request, the same for every engine).

**The same prompt.** The engines render the chat template and tokenise it in their own code, and
an extra token there would be a different question. Before its clock starts each run asks about
one filing and refuses to go on unless the server counts the prompt tokens vLLM counted in every
run so far (`check_prompt`).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from boundary import ChatResponse
from smallprint.data.build import SplitItem

from ballast import cost
from ballast.headline import TARGET_S
from ballast.reclaim.recovery import wilson
from ballast.replay.client import RequestRecord
from ballast.requests import grade

ENGINES = {
    "vllm": "vLLM 0.30.0",
    "triton": "Triton 2.74.0 (vLLM 0.31.0)",
    "trtllm": "TensorRT-LLM 1.3.0",
}
#: (concurrency, which third of the filings), in the order they run; None is all 705.
LEVELS: tuple[tuple[int, int | None], ...] = ((64, None), (4, 0), (2, 1), (8, 2), (1, 0))
PARTS = 3
MACHINE = "g6.xlarge"

#: The first test filing, and its prompt's length under vLLM: the same in the closed runs at
#: concurrency 1, 8 and 64 (51802234836, 51809038685, 51811404655), as for all 705 filings.
PROMPT_FILING = "0000008818-25-000003"
PROMPT_TOKENS = 3453


class PromptDiffers(ValueError):
    """The server did not read the prompt the other engines read."""


def part_for(concurrency: int) -> int | None:
    for level, part in LEVELS:
        if level == concurrency:
            return part
    raise ValueError(f"{concurrency} is not a level of the engine table: {LEVELS}")


def filings_for[T](items: Sequence[T], concurrency: int) -> list[T]:
    part = part_for(concurrency)
    return (
        list(items)
        if part is None
        else list(items[part * len(items) // PARTS : (part + 1) * len(items) // PARTS])
    )


def check_prompt(response: ChatResponse) -> None:
    """Refuse a server that answered nothing, or read a different number of prompt tokens."""
    if not response.ok or not response.text:
        raise PromptDiffers(f"the first request came back {response.status} with no answer")
    # Tokens served from the prefix cache were still in the prompt.
    u = response.usage
    read = u.input_tokens + u.cache_read_tokens + u.cache_write_tokens
    if read != PROMPT_TOKENS:
        raise PromptDiffers(f"the server read {read} prompt tokens, vLLM reads {PROMPT_TOKENS}")


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def extract(run: Path, prices: cost.Prices, items: Sequence[SplitItem]) -> dict[str, Any]:
    """One engine run reduced to its committed record."""
    header = _json(run / "run.json")
    if header.get("kind") != "engine":
        raise ValueError(f"{run.name} is not an engine run")
    if header["environment"] != "measured":
        raise ValueError(f"{run.name} is a {header['environment']} run; only measured runs count")
    if header["engine"] not in ENGINES:
        raise ValueError(f"{run.name}: unknown engine {header['engine']!r}")
    records = [
        RequestRecord.model_validate_json(line)
        for line in (run / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if line
    ]
    due = [i.item.item_id for i in filings_for(items, header["concurrency"])]
    if [r.filing_id for r in records] != due:
        raise ValueError(f"{run.name}: an engine run answers its level's filings once, in order")
    outcomes = grade.grade(records, items)
    return {
        "run_id": header["run_id"],
        "engine": header["engine"],
        "concurrency": header["concurrency"],
        "started_at_utc": _json(run / "result.json")["started_at_utc"],
        "span_s": round(max(r.done_s for r in records), 3),
        "usd_per_hour": prices.on_demand[MACHINE],
        "prices_read_on": prices.read_on.isoformat(),
        "rows": [
            [
                o.filing_id,
                None if o.latency_s is None else round(o.latency_s, 3),
                int(o.correct),
                o.fields,
                o.answer_sha,
            ]
            for o in outcomes
        ],
    }


def write(record: Mapping[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{record['run_id']}.json"
    path.write_text(json.dumps(record, separators=(",", ":")) + "\n", encoding="utf-8")
    return path


def read_all(out_dir: Path) -> list[dict[str, Any]]:
    return [_json(p) for p in sorted(out_dir.glob("*.json"))]


# --- The table -------------------------------------------------------------------------------

REPS = 2000


def _arrays(r: Mapping[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """Latency (inf when it never finished) and whether every field was right."""
    lat = np.array([math.inf if row[1] is None else row[1] for row in r["rows"]], dtype=np.float64)
    return lat, np.array([row[2] for row in r["rows"]], dtype=np.float64)


def _draws(n: int, seed: int = 0) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, n, (REPS, n))


def _ci(x: np.ndarray) -> tuple[float, float]:
    lo, hi = np.quantile(x, [0.025, 0.975], method="nearest")
    return float(lo), float(hi)


def stats(r: Mapping[str, Any], usd_per_hour: float) -> dict[str, tuple[float, float, float]]:
    """Point and 95% interval over requests. In a closed loop the rate is the requests in
    flight over the mean time each took, so redrawing the requests redraws the rate; the
    measured span fixes the point. A run with a failed request has no such mean, and its rate
    is given without an interval."""
    lat, right = _arrays(r)
    n = len(lat)
    idx = _draws(n)
    rate = n / float(r["span_s"])
    whole = bool(np.isfinite(lat).all())
    rates = rate * lat.mean() / lat[idx].mean(axis=1) if whole else np.full(REPS, rate)
    inside = lat <= TARGET_S
    share = inside[idx].mean(axis=1)
    correct = right[idx].mean(axis=1)
    out = {
        "rate": (rate, *_ci(rates)),
        "good": (rate * float(inside.mean()), *_ci(rates * share)),
    }
    for name, q in (("p50", 0.5), ("p95", 0.95)):
        at = np.quantile(lat[idx], q, axis=1, method="higher")
        out[name] = (float(np.quantile(lat, q, method="higher")), *_ci(at))
    usd = usd_per_hour / 3600 * 1000
    if right.mean() > 0:
        out["usd"] = (
            usd / (rate * float(right.mean())),
            *_ci(usd / (rates * np.maximum(correct, 1 / n))),
        )
    return out


def against(r: Mapping[str, Any], base: Mapping[str, Any]) -> tuple[float, float, float] | None:
    """The engine's rate over vLLM's at the same level, paired by filing; None when either run
    lost a request."""
    if [x[0] for x in r["rows"]] != [x[0] for x in base["rows"]]:
        raise ValueError(f"{r['run_id']} and {base['run_id']} answered different filings")
    a, b = _arrays(r)[0], _arrays(base)[0]
    if not (np.isfinite(a).all() and np.isfinite(b).all()):
        return None
    idx = _draws(len(a))
    point = (len(a) / float(r["span_s"])) / (len(b) / float(base["span_s"]))
    scale = point / (b.mean() / a.mean())
    return (point, *_ci(scale * b[idx].mean(axis=1) / a[idx].mean(axis=1)))


def _cell(t: tuple[float, float, float], d: int) -> str:
    return " ".join([f"{t[0]:.{d}f}", f"[{t[1]:.{d}f}, {t[2]:.{d}f}]"])


def _share(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.0f}% [{100 * lo:.0f}, {100 * hi:.0f}]"


def table(runs: Sequence[Mapping[str, Any]]) -> str:
    by: dict[tuple[str, int], Mapping[str, Any]] = {}
    for r in runs:
        key = (str(r["engine"]), int(r["concurrency"]))
        if key in by:
            raise ValueError(f"{key} was measured twice; the table takes one run of each")
        by[key] = r
    if not any(e == "vllm" for e, _ in by):
        raise ValueError("no vLLM run: the other engines are read against it")
    priced = {(float(r["usd_per_hour"]), str(r["prices_read_on"])) for r in runs}
    if len(priced) != 1:
        raise ValueError(f"the runs were priced from more than one price file: {sorted(priced)}")
    ((usd_per_hour, read_on),) = priced
    dates = sorted({str(r["started_at_utc"])[:10] for r in runs})
    when = dates[0] if len(dates) == 1 else f"{dates[0]} to {dates[-1]}"
    lines = [
        f"**The engines on one card.** 06's 2B in bf16, the same weights and prompts, on one "
        f"g6.xlarge (L4) in us-east-1, {when}; closed loop, temperature 0, "
        f"705 test filings at 64 in flight and a fixed third of them at each other level. Inside "
        f"the target is send to last token within {TARGET_S} s; answered inside it is the rate "
        f"times that share, which is what the card is worth to someone waiting. Rate against "
        f"vLLM is paired by filing. 95% intervals over requests (bootstrap; Wilson for shares), "
        f"from one run of each, so they do not cover a second machine or day. US$ at the "
        f"on-demand price of {read_on}, US${usd_per_hour:.4f} an hour, card busy. Triton's image "
        f"carries a newer vLLM than the first rows, so its gap is the server and the version "
        f"together, and its vLLM gets 0.8 of the card, not 0.9, since Triton holds some itself. "
        f"TensorRT-LLM runs with FlashInfer attention; its default does not serve this model on "
        f"an L4. Generated by `ballast report` from results/engines/.",
        "",
        "| Engine | In flight | Requests | Failed | Requests a second | Rate against vLLM | "
        "p50 (s) | p95 (s) | Inside target | Answered inside target, a second | "
        "All fields right | US$ per 1,000 correct |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for engine, label in ENGINES.items():
        for c in sorted(level for level, _ in LEVELS):
            run = by.get((engine, c))
            if run is None:
                continue
            s = stats(run, usd_per_hour)
            lat, right = _arrays(run)
            n = len(lat)
            base = by.get(("vllm", c))
            ratio = "reference" if engine == "vllm" else ""
            if engine != "vllm" and base is not None:
                t = against(run, base)
                ratio = "requests failed" if t is None else _cell(t, 2)
            lines.append(
                f"| {label} | {c} | {n} | {int(np.isinf(lat).sum())} | {_cell(s['rate'], 2)} | "
                f"{ratio} | {_cell(s['p50'], 1)} | {_cell(s['p95'], 1)} | "
                f"{_share(int((lat <= TARGET_S).sum()), n)} | {_cell(s['good'], 2)} | "
                f"{_share(int(right.sum()), n)} | "
                f"{_cell(s['usd'], 2) if 'usd' in s else 'none correct'} |"
            )
    return "\n".join(lines)
