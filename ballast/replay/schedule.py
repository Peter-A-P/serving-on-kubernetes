"""A replay schedule: a sealed window's arrivals, thinned, each mapped to a filing."""

from __future__ import annotations

from ballast.replay.client import Scheduled
from ballast.trace.fetch import Arrivals
from ballast.trace.mapping import FilingSet
from ballast.trace.thin import thin
from ballast.trace.windows import Window


def build(
    arrivals: Arrivals, window: Window, *, p: float, seed: int, filings: FilingSet
) -> list[Scheduled]:
    """The requests a replay of `window` at thinning `p` sends, in order.

    The thinning draw is over the window's own arrivals, so the same window, p and seed give
    the same schedule whatever else the trace holds. The filing an arrival sends depends on
    the arrival alone (ballast.trace.mapping), not on p, so a thinner replay sends a subset
    of the same requests.
    """
    inside = arrivals.between(window.start_us, window.end_us)
    if len(inside) != window.arrivals:
        raise ValueError(
            f"window {window.name} sealed with {window.arrivals} arrivals, trace has "
            f"{len(inside)}; the trace on disk is not the one the windows were sealed on"
        )
    kept = thin(len(inside), p, seed).kept
    out: list[Scheduled] = []
    for i in kept.tolist():
        t = int(inside.t_us[i])
        out.append(
            Scheduled(
                request_id=f"{arrivals.source}:{t}:{i}",
                offset_s=(t - window.start_us) / 1e6,
                arrival_us=t,
                filing_id=filings.filing_for(arrivals.source, t),
            )
        )
    return out
