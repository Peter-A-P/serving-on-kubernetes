# The scaler, tuned and frozen

Configuration C's thresholds were chosen on 2026-12-03, before any measured replay, and frozen
in `seal/scaler.json` (PLAN.md 2.6, amended 2026-12-03). `tests/test_chart.py` fails if the
chart's scaler block differs from the seal, and CI refuses a commit that changes the seal
without changing PLAN.md. Everything here is development work on unsealed hours; none of it
is a reported result.

## What it was tuned on

- **Hours:** three trace hours outside the sealed windows, picked by the same rules with a
  different seed (`tune/windows.json`, docs/data.md): busiest 2024-05-14 18:00, ramp
  2024-05-16 12:00, quiet 2024-05-12 12:00, each thinned at p 0.03.
- **Server:** the mock fitted to one L4 running 06's 2B (docs/mock.md), with a 1020 s cold
  start, which is how long the first GPU session's replica took with weights from the Hugging
  Face hub.
- **Goal:** p95 send-to-last-token within 7.1 s (1.25 times the L4's unloaded p95) on every
  tuning hour, failed requests counted as never finishing. Among settings that meet it, the
  fewest replica-hours. If none meets it, the smallest worst excess, then the fewest
  replica-hours. The rule was written in `ballast/tune/search.py` before the search ran.

## The search

96 settings (running threshold 2 to 12, waiting threshold 1 or 4, 1 or 2 pods per scale-up,
scale-down stabilization 300, 900 or 1800 s), each on the three hours at 300 s and 1020 s cold
starts, in the simulation (`ballast/tune/sim.py`). The rule picks at the slower cold start.
`ballast scaler tune` reproduces `tune/search.json` (every row).

**Chosen:** add a replica above 8 running requests per replica or 1 waiting, one pod per
scale-up, scale down after 300 s of lower demand. Minimum 1, maximum 3.

The waiting threshold made no difference: 1 and 4 gave identical runs, because a replica
reached 8 running long before any request waited. Settings with 6 running gave the ramp hour
more headroom (p95 6.4 s) for about 3% more replica-hours over the three hours.

## Confirmed on k3d

The chosen thresholds, replayed for a full hour on each tuning hour on k3d against the fitted
mock, with real KEDA, Prometheus and the HPA (replica counts sampled every 15 s):

| Tuning hour | Requests | Failed | p95, simulated | p95, k3d | Replica-hours, simulated | Replica-hours, k3d | Replicas at most |
|---|---:|---:|---:|---:|---:|---:|---:|
| busiest | 8,893 | 0 | 9.28 s | 9.86 s | 3.08 | 2.99 | 3 |
| ramp | 2,852 | 0 | 6.90 s | 7.40 s | 1.83 | 1.82 | 2 |
| quiet | 622 | 0 | 5.78 s | 6.07 s | 1.03 | 1.01 | 1 |

k3d agrees with the simulation within 7% on p95 and 3% on replica-hours, inside the 15%
agreed beforehand, so the seal was written. k3d is the slower of the two by 5 to 7%,
consistently: the mock's per-token sleeps on a laptop overshoot. On k3d the ramp hour lands
at 7.40 s, just over the goal.

## What it found

- **No threshold meets the goal on the busiest hour with a 17-minute cold start.** Every one of
  the 96 settings gives 9.28 to 9.36 s. C starts the hour with one replica; the second is
  asked for within a minute and serves 17 minutes later, and those 17 minutes set the p95. At a
  300 s cold start the same thresholds give 7.67 s. The scaler cannot fix a slow cold start;
  only a faster weight cache can (PLAN.md 2.8).
- **One L4 sustains about 0.9 requests a second within the goal** (simulated: Poisson arrivals
  at 1.0 a second give p95 7.26 s). The busiest tuning hour averages 82.8 arrivals a second, so
  three L4s need it thinned to about p 0.03.

## Tried and rejected

The first k3d confirmation came back at p95 2.0 s on the busiest hour against 9.28 s
simulated. The mock streamed its 36-character canned answer one character a token and
stopped there, so a fitted 210-token answer took 36 decode steps. Fixed in the mock (a test
now checks that a 120-token answer takes 120 steps), and the confirmation was run again from
scratch. Every earlier k3d replay used the capped mock; none was reported.
