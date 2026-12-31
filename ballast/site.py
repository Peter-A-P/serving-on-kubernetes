"""Builds the results site from `site/` into `site/out/` (`ballast site`).

The numbers in the pages are the README's own cells, read back from the tables `ballast report`
wrote there, so the page and the README cannot disagree. A page asks for one with a {{token}};
the build refuses a token nothing supplies and a value no page uses. Three charts need more than
a table holds and are computed here from the same committed records: the arrivals a minute, the
bill's parts, and the share answered within each wait a reader can pick.

The architecture page is rendered from docs/architecture.md: one section per diagram.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np

from ballast import headline

TOKEN = re.compile(r"\{\{(\w+)\}\}")
CELL = re.compile(r"^([+-]?[\d.,]+|inf)%?(?: \[([^,\]]+(?:,\d{3})*), ([^\]]+)\])?%?$")
#: The waits the reader can pick, in seconds; the target is one of them.
WAITS: tuple[float, ...] = (
    *(3.0, 3.5, 4.0, 4.5, headline.TARGET_S, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0),
    *(9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 20.0, 30.0),
)
#: "Answers in time" in the picker: 95 requests in 100.
ENOUGH = 0.95
SHORT = {
    "A": "One machine left on",
    "B": "Three machines always on",
    "C": "Cluster that scales itself",
    "D": "Cluster that scales to zero",
}
LEVELS = (("busiest", 0.03), ("busiest", 0.01), ("busiest", 0.003), ("ramp", 0.03), ("quiet", 0.03))


class SiteError(RuntimeError):
    pass


# --- The README's tables ----------------------------------------------------------------------


def rows(readme: str, name: str) -> list[dict[str, str]]:
    """One of `ballast report`'s tables, a row a dict by column heading."""
    found = re.search(rf"<!-- report:{name} -->\n(.*?)<!-- /report:{name} -->", readme, re.S)
    if found is None:
        raise SiteError(f"the README has no {name} table")
    lines = [x for x in found[1].splitlines() if x.startswith("|")]
    if len(lines) < 3:
        raise SiteError(f"the README's {name} table is empty; run `ballast report`")
    cells = [[c.strip() for c in x.strip().strip("|").split("|")] for x in lines]
    return [dict(zip(cells[0], c, strict=True)) for c in cells[2:]]


def _number(text: str) -> float | None:
    text = text.strip().replace(",", "")
    return None if text == "inf" else float(text)


def estimate(cell: str) -> dict[str, float | None]:
    """`0.14 [0.13, 0.14]` as numbers; an unbounded one is null."""
    found = CELL.match(cell)
    if found is None:
        raise SiteError(f"not an estimate: {cell!r}")
    v = _number(found[1])
    if found[2] is None:
        return {"v": v, "lo": v, "hi": v}
    lo, hi = cell[cell.index("[") + 1 : cell.index("]")].split(", ")
    return {"v": v, "lo": _number(lo), "hi": _number(hi)}


def _point(cell: str) -> str:
    return cell.split(" ")[0].rstrip("%")


def _range(cell: str) -> str:
    return cell[cell.index("[") + 1 : cell.index("]")].replace(", ", " to ")


def _pick(table: Sequence[Mapping[str, str]], **by: str) -> Mapping[str, str]:
    found = [r for r in table if all(r[k.replace("_", " ")] == v for k, v in by.items())]
    if len(found) != 1:
        raise SiteError(f"{by} names {len(found)} rows, not one")
    return found[0]


def _headline(readme: str) -> dict[tuple[str, str, float], dict[str, str]]:
    return {
        (r["Configuration"][0], r["Trace window"], float(r["p"])): r
        for r in rows(readme, "headline")
    }


# --- What the tables do not hold --------------------------------------------------------------


def _cells(records: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str, float], list[Any]]:
    out: dict[tuple[str, str, float], list[Any]] = {}
    for r in records:
        out.setdefault((r["configuration"], r["window"], float(r["p"])), []).append(r)
    return out


def within(
    records: Sequence[Mapping[str, Any]], *, reps: int = 2000, seed: int = 0
) -> list[list[float]]:
    """The share answered within each of WAITS, with the headline table's own block bootstrap:
    the same draws, so at the target it is the table's cell."""
    blocks = headline._blocks(records)
    hits = np.array([[(b[:, 0] <= w).sum() for w in WAITS] for b in blocks], dtype=np.float64)
    sizes = np.array([len(b) for b in blocks], dtype=np.float64)
    rng = np.random.default_rng(seed)
    n = len(blocks)
    draws = np.array([rng.integers(0, n, n) for _ in range(reps)])
    boots = hits[draws].sum(axis=1) / sizes[draws].sum(axis=1)[:, None]
    lo = np.quantile(boots, 0.025, axis=0, method="lower")
    hi = np.quantile(boots, 0.975, axis=0, method="higher")
    point = hits.sum(axis=0) / sizes.sum()
    return [[round(float(x), 4) for x in t] for t in zip(point, lo, hi, strict=True)]


def _rate(records: Sequence[Mapping[str, Any]]) -> float:
    return float(records[0]["requests"]) / headline.WINDOW_S


def _picker(
    cells: Mapping[tuple[str, str, float], list[Any]],
    table: Mapping[tuple[str, str, float], Mapping[str, str]],
) -> list[dict[str, Any]]:
    out = []
    for window, p in LEVELS:
        here = [c for c in headline.CONFIGURATIONS if (c, window, p) in cells]
        setups: list[dict[str, Any]] = [
            {
                "key": c,
                "name": SHORT[c],
                "cost": estimate(table[c, window, p]["Cost per 1,000 correct (US$)"]),
                "within": within(cells[c, window, p]),
            }
            for c in here
        ]
        cheapest: list[str | None] = []
        for i in range(len(WAITS)):
            good = [s for s in setups if s["within"][i][0] >= ENOUGH]
            best = min(good, key=lambda s: s["cost"]["v"], default=None)
            cheapest.append(None if best is None else best["key"])
        out.append(
            {
                "window": window,
                "rate": round(_rate(cells[here[0], window, p]), 2),
                "setups": setups,
                "cheapest": cheapest,
            }
        )
    return out


def _arrivals(cells: Mapping[tuple[str, str, float], list[Any]]) -> list[dict[str, Any]]:
    """Requests sent in each minute of the hour, as replayed (configuration A's runs)."""
    out = []
    for window in headline.WINDOWS:
        run = cells["A", window, 0.03][0]
        at = np.array([o[0] for o in run["outcomes"]])
        counts = np.bincount((at // 60).astype(int).clip(0, 59), minlength=60)
        out.append({"window": window, "minutes": [int(x) for x in counts]})
    return out


def _bill(records: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """The hour's bill by part, the mean of a configuration's runs."""
    lines = [r["cost"]["lines"] for r in records]
    mean = {k: sum(float(x[k]) for x in lines) / len(lines) for k in lines[0]}
    return {
        "gpu": round(mean["gpu"], 3),
        "system": round(mean["system"], 3),
        "eks": round(mean["eks"], 3),
        "rest": round(mean["disk"] + mean["ipv4"], 3),
    }


def data(repo: Path) -> dict[str, Any]:
    """Everything the charts draw."""
    readme = (repo / "README.md").read_text(encoding="utf-8")
    cells = _cells(headline.read_all(repo / "results" / "replays"))
    table = _headline(readme)
    answers = rows(readme, "answers")
    return {
        "target": headline.TARGET_S,
        "waits": list(WAITS),
        "picker": _picker(cells, table),
        "arrivals": _arrivals(cells),
        "breakeven": [
            {
                "rate": r["Requests a second"],
                "A": estimate(r["A: per 1,000 correct (US$)"]),
                "C": estimate(r["C: per 1,000 correct (US$)"]),
            }
            for r in rows(readme, "breakeven")
        ],
        "bill": [
            {"name": SHORT[c], "parts": _bill(cells[c, "busiest", 0.03])}
            for c in headline.CONFIGURATIONS
        ],
        "coldstart": [
            {
                "name": r["Weights from"],
                "total": estimate(r["Total less the wait"]),
                "parts": [
                    estimate(r[k])["v"]
                    for k in (
                        "Node launched",
                        "Image pulled",
                        "Weights present",
                        "Loaded",
                        "First token",
                    )
                ],
            }
            for r in rows(readme, "coldstart")
        ],
        "reclaim": [
            {"name": r["Arm"], "failed": estimate(r["Failed after the notice"].split(", ", 1)[1])}
            for r in rows(readme, "reclaim")
        ],
        "answers": [
            {
                "mode": "invariant" if "invariant" in r["Mode"] else "default",
                "at": int(r["Concurrency"]),
                "same": estimate(r["Answers identical"]),
                "rate": r["Requests a second"],
            }
            for r in answers
            if r["Mode"].startswith("vLLM") and r["Answers identical"] != "reference"
        ],
        "engines": [
            {
                "engine": r["Engine"].split(" ")[0],
                "at": int(r["In flight"]),
                "inside": estimate(r["Inside target"]),
                "rate": estimate(r["Requests a second"]),
            }
            for r in rows(readme, "engines")
        ],
        "scorers": [
            {
                "scorer": "card" if r["Scorer"].startswith("09") else "transfer",
                "on": "gpu" if r["Served by"].endswith("L4") else "cpu",
                "rows": int(r["Rows a call"].replace(",", "")),
                "usd": estimate(r["US$ per million scores"]),
            }
            for r in rows(readme, "scorers")
            if r["US$ per million scores"] != "not priced"
        ],
    }


# --- The pages' numbers -----------------------------------------------------------------------


def _table_rows(readme: str) -> str:
    """The busiest hour's rows of the headline table, as HTML."""
    out = []
    for (c, window, p), r in _headline(readme).items():
        if (window, p) != ("busiest", 0.03):
            continue

        def cell(name: str, row: Mapping[str, str] = r) -> str:
            text = row[name]
            suffix = "%" if text.endswith("]%") else ""
            if _point(text) == "inf":
                return '<td class="num">never</td>'
            gap = _range(text).replace("inf", "never")
            return (
                f'<td class="num">{_point(text)}{suffix} <span class="interval">[{gap}]</span></td>'
            )

        gate = "passes" if r["Gate vs unloaded"].startswith("pass") else "rejected"
        mark = "better" if gate == "passes" else "worse"
        out.append(
            f"<tr{' class=' + chr(34) + 'reference' + chr(34) if c == 'A' else ''}>"
            f'<th scope="row" class="wrap">{SHORT[c]}</th>'
            + cell("Cost per 1,000 correct (US$)")
            + cell("Correct")
            + cell("p50 (s)")
            + cell("p95 (s)")
            + cell("Inside target")
            + f'<td class="num">{r["Failed"]} of {r["Requests"]}</td>'
            f'<td class="{mark}">{gate}</td></tr>'
        )
    return "\n          ".join(out)


def values(repo: Path) -> dict[str, str]:
    """Every string a page may ask for."""
    readme = (repo / "README.md").read_text(encoding="utf-8")
    head, even = _headline(readme), rows(readme, "breakeven")
    cold = {r["Weights from"]: r for r in rows(readme, "coldstart")}
    arms = {r["Arm"]: r for r in rows(readme, "reclaim")}
    same, engines, scorers = (rows(readme, n) for n in ("answers", "engines", "scorers"))
    cells = _cells(headline.read_all(repo / "results" / "replays"))
    code = [p for p in (repo / "ballast").rglob("*.py")]
    tests = "\n".join(p.read_text(encoding="utf-8") for p in (repo / "tests").glob("test_*.py"))
    out: dict[str, str] = {"headline_rows": _table_rows(readme)}

    for name, r in zip(("busy", "mid", "low"), even, strict=True):
        ratio = r["C over A"]
        out[f"ratio_{name}"] = _point(ratio)
        out[f"rate_{name}"] = r["Requests a second"]
    for name, r in (("busy", even[0]), ("low", even[2])):
        for c in "AC":
            out[f"inside_{c.lower()}_{name}"] = _point(r[f"{c}: inside target"]) + "%"
    for c in "AC":
        out[f"cost_{c.lower()}_busy"] = _point(even[0][f"{c}: per 1,000 correct (US$)"])

    inside_b = head["B", "busiest", 0.03]
    out["cost_b_busy"] = _point(inside_b["Cost per 1,000 correct (US$)"])
    out["inside_b_busy"] = _point(inside_b["Inside target"]) + "%"
    out["correct_a_busy"] = _point(head["A", "busiest", 0.03]["Correct"]) + "%"
    out["requests"] = f"{sum(int(r['Requests'].replace(',', '')) for r in head.values()):,}"
    out["hours"] = str(sum(int(r["Runs"]) for r in head.values()))
    for name in ("ramp", "quiet"):
        out[f"rate_{name}"] = f"{_rate(cells['A', name, 0.03]):.2f}"
    quiet = head["D", "quiet", 0.03]
    out["zero_failed"], out["zero_sent"] = quiet["Failed"], quiet["Requests"]
    out["zero_hour"] = quiet["Cost of the hour (US$)"]
    out["cluster_quiet_hour"] = head["C", "quiet", 0.03]["Cost of the hour (US$)"]

    low_c, low_a = _bill(cells["C", "busiest", 0.003]), _bill(cells["A", "busiest", 0.003])
    out["fixed"] = f"{low_c['system'] + low_c['eks']:.2f}"
    out["spot_saved"] = f"{low_a['gpu'] - low_c['gpu']:.2f}"

    for name, arm in (("hub", "Hugging Face hub"), ("baked", "Baked machine image")):
        cell = cold[arm]["Total less the wait"]
        out[f"cold_{name}"] = _point(cell)
        out[f"cold_{name}_minutes"] = f"{float(_point(cell)) / 60:.0f}"
    out["cold_baked_range"] = _range(cold["Baked machine image"]["Total less the wait"])
    out["cold_starts"] = str(sum(int(r["Starts"]) for r in cold.values()))

    lost = {k: r["Failed after the notice"].split(", ", 1) for k, r in arms.items()}
    for name, arm in (("none", "Neither"), ("spare", "Spare only")):
        n, of = lost[arm][0].split(" of ")
        out[f"lost_{name}_count"] = f"{int(n):,} of {int(of):,}"
    out["lost_handler"] = _point(lost["Handler only"][1]) + "%"
    out["lost_both"] = _point(lost["Handler and spare"][1]) + "%"

    full = _pick(same, Mode="vLLM default", Concurrency="64")
    out["same_64"] = _point(full["Answers identical"]) + "%"
    out["same_64_range"] = _range(full["Answers identical"]) + "%"
    replayed = next(r for r in same if r["Mode"].startswith("Under the replay, configuration C"))
    out["same_replay"] = _point(replayed["Answers identical"]) + "%"
    invariant = [
        float(_point(r["Answers identical"]))
        for r in same
        if r["Mode"] == "vLLM batch-invariant" and r["Answers identical"] != "reference"
    ]
    out["same_invariant_low"] = f"{min(invariant):.1f}"
    out["same_invariant_high"] = f"{max(invariant):.1f}%"

    two = {r["Engine"].split(" ")[0]: r for r in engines if r["In flight"] == "2"}
    for name in ("vLLM", "Triton", "TensorRT-LLM"):
        key = name.lower().replace("-", "_")
        out[f"two_{key}"] = _point(two[name]["Inside target"]) + "%"
    ratios = [
        float(_point(r["Rate against vLLM"]))
        for r in engines
        if r["Rate against vLLM"] != "reference"
    ]
    out["engine_slowest"], out["engine_fastest"] = f"{min(ratios):.2f}", f"{max(ratios):.2f}"
    many = [int(_point(r["Inside target"])) for r in engines if int(r["In flight"]) >= 4]
    out["engine_many"] = f"{max(many)}%"

    def usd(scorer: str, served: str, batch: str) -> float:
        found = [
            r
            for r in scorers
            if r["Scorer"].startswith(scorer)
            and r["Served by"].startswith(served)
            and r["Rows a call"] == batch
            and r["US$ per million scores"] != "not priced"
        ]
        return float(_point(found[0]["US$ per million scores"]))

    for key, project in (("card", "09"), ("transfer", "17")):
        one = usd(project, "Triton", "1") / usd(project, "ONNX", "1")
        batch = usd(project, "ONNX", "1,024") / usd(project, "Triton", "1,024")
        out[f"gpu_dearer_{key}"], out[f"gpu_cheaper_{key}"] = f"{one:.0f}", f"{batch:.0f}"

    out["tests"] = str(len(re.findall(r"^(?:async )?def test_", tests, re.M)))
    lines = sum(1 for p in code for x in p.read_text(encoding="utf-8").splitlines() if x.strip())
    out["code_lines"] = f"{lines:,}"
    return out


# --- Building ---------------------------------------------------------------------------------


def fill(text: str, supplied: Mapping[str, str], name: str) -> tuple[str, set[str]]:
    used = set(TOKEN.findall(text))
    if missing := used - set(supplied):
        raise SiteError(f"{name} asks for {sorted(missing)}, which nothing supplies")
    return TOKEN.sub(lambda m: supplied[m.group(1)], text), used


def _inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", text)


def architecture(docs: Path) -> str:
    out = []
    document = (docs / "architecture.md").read_text(encoding="utf-8")
    for section in re.split(r"^## ", document, flags=re.M)[1:]:
        title, _, body = section.partition("\n")
        blocks = [b.strip() for b in body.strip().split("\n\n") if b.strip()]
        image = re.fullmatch(r"!\[(.*)\]\(architecture/([^)]+\.svg)\)", blocks[0], re.S)
        if image is None:
            raise SiteError(f"docs/architecture.md: {title!r} does not open with a diagram")
        alt, name = " ".join(image[1].split()), image[2]
        svg = (docs / "architecture" / name).read_text(encoding="utf-8")
        size = re.search(r'width="([\d.]+)" height="([\d.]+)"', svg)
        dims = f' width="{size[1]}" height="{size[2]}"' if size else ""
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        prose = "\n".join(f"      <p>{_inline(' '.join(b.split()))}</p>" for b in blocks[1:])
        out.append(
            f'  <section class="section" id="{slug}">\n    <h2>{_inline(title.strip())}</h2>\n'
            f'    <figure class="arch-figure"><a href="architecture/{name}">'
            f'<img src="architecture/{name}"{dims} alt="{html.escape(alt)}"></a></figure>\n'
            f'    <div class="prose">\n{prose}\n    </div>\n  </section>\n'
        )
    return "\n".join(out)


def build(repo: Path, version: str, built: str) -> Path:
    source, out = repo / "site", repo / "site" / "out"
    supplied = values(repo) | {
        "version": version,
        "built": built,
        "architecture_sections": architecture(repo / "docs"),
    }
    pages: dict[str, str] = {}
    used: set[str] = set()
    for page in sorted(source.glob("*.html")):
        pages[page.name], asked = fill(page.read_text(encoding="utf-8"), supplied, page.name)
        used |= asked
    if unused := set(supplied) - used:
        raise SiteError(f"{sorted(unused)} are supplied and no page uses them")
    # Emptied, not removed: a preview server may be holding the folder.
    for old in out.iterdir() if out.exists() else ():
        shutil.rmtree(old) if old.is_dir() else old.unlink()
    shutil.copytree(source, out, ignore=shutil.ignore_patterns("*.html", "out"), dirs_exist_ok=True)
    (out / "architecture").mkdir()
    for svg in (repo / "docs" / "architecture").glob("*.svg"):
        shutil.copy2(svg, out / "architecture" / svg.name)
    for name, text in pages.items():
        (out / name).write_text(text, encoding="utf-8", newline="\n")
    series = json.dumps(data(repo), separators=(",", ":"), allow_nan=False)
    (out / "data.json").write_text(series, encoding="utf-8", newline="\n")
    return out
