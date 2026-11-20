"""The sealed windows' arrivals, cut from the trace once and committed beside the seal.

A replay inside the cluster needs only the three windows, about 390,000 of the trace's 16.8
million rows. Fetching and parsing the 690 MB trace in every session would cost minutes and
gigabytes of memory on the system node, so `ballast windows extract` cuts the windows out
once, on a machine that has the verified trace, and writes them to `seal/arrivals.npz` with
a sidecar `seal/arrivals.json` that records:

- the seal's digest and the trace's sha256, so the extract cannot be read against another
  seal or come from another trace;
- the sha256 of the `.npz`, so an edited extract is refused;
- the arrival count per window, which `ballast.replay.schedule.build` checks again.

Arrival times only, as everywhere (CLAUDE.md): token counts are carried for the record and
never used to shape a request. The trace is CC BY 4.0; the attribution is in docs/data.md.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

from ballast.trace.fetch import Arrivals
from ballast.trace.windows import Sealed

FORMAT = 1


class ExtractBroken(ValueError):
    """The extract was edited, or does not belong to this seal."""


def cut(arrivals: Arrivals, sealed: Sealed) -> Arrivals:
    """The sealed windows' arrivals, in time order."""
    if arrivals.source != sealed.source:
        raise ExtractBroken(f"trace {arrivals.source} is not the sealed {sealed.source}")
    parts = sorted(
        (arrivals.between(w.start_us, w.end_us) for w in sealed.windows),
        key=lambda a: int(a.t_us[0]) if len(a) else 0,
    )
    for w in sealed.windows:
        n = len(arrivals.between(w.start_us, w.end_us))
        if n != w.arrivals:
            raise ExtractBroken(f"window {w.name} sealed with {w.arrivals} arrivals, trace has {n}")
    return Arrivals(
        source=arrivals.source,
        t_us=np.concatenate([p.t_us for p in parts]),
        context_tokens=np.concatenate([p.context_tokens for p in parts]),
        generated_tokens=np.concatenate([p.generated_tokens for p in parts]),
        reordered=0,
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(arrivals: Arrivals, sealed: Sealed, path: Path) -> Path:
    """Write the extract and its sidecar. Refuses to overwrite either."""
    sidecar = path.with_suffix(".json")
    for p in (path, sidecar):
        if p.exists():
            raise FileExistsError(f"{p} exists; an extract is written once, like the seal")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        np.savez_compressed(
            fh,
            t_us=arrivals.t_us,
            context_tokens=arrivals.context_tokens,
            generated_tokens=arrivals.generated_tokens,
        )
    meta = {
        "format": FORMAT,
        "source": sealed.source,
        "source_sha256": sealed.source_sha256,
        "seal_digest": sealed.digest,
        "npz_sha256": _sha256(path),
        "windows": {w.name: w.arrivals for w in sealed.windows},
        "rows": len(arrivals),
    }
    sidecar.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return path


def read(path: Path, sealed: Sealed) -> Arrivals:
    """Read an extract, refusing one that was edited or belongs to another seal."""
    meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    if meta.get("format") != FORMAT:
        raise ExtractBroken(f"extract format {meta.get('format')}, expected {FORMAT}")
    if meta["seal_digest"] != sealed.digest or meta["source_sha256"] != sealed.source_sha256:
        raise ExtractBroken("the extract was cut for a different seal or trace")
    if _sha256(path) != meta["npz_sha256"]:
        raise ExtractBroken(f"{path} does not match the sha256 in its sidecar; it was edited")
    with np.load(path) as z:
        out = Arrivals(
            source=sealed.source,
            t_us=z["t_us"].astype(np.int64),
            context_tokens=z["context_tokens"].astype(np.int32),
            generated_tokens=z["generated_tokens"].astype(np.int32),
            reordered=0,
        )
    if len(out) != meta["rows"]:
        raise ExtractBroken(f"extract has {len(out)} rows, sidecar says {meta['rows']}")
    return out
