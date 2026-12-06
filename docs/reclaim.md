# The spot reclaim

What a cheap spot node costs when AWS takes it away, and whether an interruption handler or a
warm spare is worth having (PLAN.md 2.9). Nothing here is a result yet.

## The four arms

Every run replays configuration C (`deploy/helm/ballast/values-eks-c.yaml`: the scaler on,
one to three replicas on the serve-gpu pool, spot first) and has one of its spot GPU nodes
reclaimed at a fixed point in the hour.

| Arm | Interruption handler | Warm spare |
|---|---|---|
| none | off | none |
| handler | on | none |
| spare | off | one |
| both | on | one |

**The handler** is Karpenter's own: it reads the spot interruption warnings from the session's
SQS queue (`deploy/terraform/session`, `settings.interruptionQueue`), cordons and drains the
node on the two-minute notice and asks for a replacement at once. Off, Karpenter is installed
without the queue and learns that the node is gone only when the instance is.

**The warm spare** is one more ready vLLM replica outside the scaler (`spare.enabled` in the
chart): a second deployment, `<release>-server-spare`, pinned to an on-demand node so the
reclaim cannot take it, behind the same Service, so it takes its share of the traffic all the
time and all of it when the scaled replicas are gone. The scaler's query leaves it out
(`ballast_dev_role!="spare"`, the pod label as Prometheus maps it), so the scaled replicas are
counted as they would be without it; the spare's load is simply not theirs.

## The schedule (`seal/reclaim.json`)

Sealed on 2026-12-05, before any reclaim run, and a plan amendment to change: configuration C
on the ramp hour at p 0.03 (the thinning the scaler was tuned at), the notice 1,200 s into the
replay, to the oldest ready spot node of the serve-gpu pool holding a scaled replica, and the
order the arms run in each of the two sessions, drawn from seed 20261204:

| Session | Order |
|---|---|
| 1 | spare, handler, none, both |
| 2 | handler, spare, both, none |

## One run (`.github/workflows/reclaim.yml`)

Four arms and their settling do not fit in one six-hour session lock, so each reclaim session
runs in two locks, its first two arms and then its last two, in the sealed order.


1. Preflight, in a minute: FIS's service-linked role and the session's `ballast-fis` role
   exist, the serve-gpu pool exists, can launch spot and has a ready node class, and for an
   arm with the spare, the on-demand G quota has room for it. Without the first, run
   47528920372 replayed two full hours before FIS refused the notice. Then set the arm:
   Karpenter with or without its interruption queue, the spare on or off.
2. Wait for the cluster to settle: one scaled replica ready, on a spot node, the spare ready
   if the arm has one, nothing scaling. A scaled replica that started on demand (spot was
   full) is moved once by deleting its node claim; if Karpenter puts it on demand again, the
   run goes ahead and step 4 records it as not a reclaim. Without this the first two runs
   found nothing to reclaim (PLAN.md 2.9, second amendment).
3. Start the replay Job, and beside it `ballast reclaim watch`: every 5 s, the ready scaled
   and spare replicas and the serve-gpu nodes.
4. At 1,200 s after the replay's container started, `ballast reclaim kill` picks the node by
   the sealed rule and has FIS send it the notice. If there is no such node (every replica on
   demand, because spot was full), the run is kept, reported, and not counted as a reclaim.
5. When the replay ends: how each GPU instance ended, as EC2 recorded it
   (`ballast reclaim instances`), the cluster's events, Karpenter's log, and
   `ballast reclaim summary`.

## What is reported (`ballast/reclaim/recovery.py`)

- **Seconds to full capacity**: from the notice until as many replicas are ready to serve as
  were just before it; zero if the count never fell, none if it was not back by the end.
- **Failed requests**: of those sent in the 900 s after the notice, the ones that did not
  succeed (a timeout or an error). Retries are off in every run, so none were retried; the
  plan's "requests retried" is zero by construction and is reported as such.
- **Latency during recovery**: p95 send to last token over the 900 s after the notice, a
  failure counted as never finishing, against the 900 s before it.
- **Unplanned reclaims**: any other GPU instance that ended in a spot termination. Kept and
  reported, never filtered out.
