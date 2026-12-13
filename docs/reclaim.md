# The spot reclaim

What a cheap spot node costs when AWS takes it away, and whether an interruption handler or a
warm spare is worth having (PLAN.md 2.9). The table is in the README; the runs behind it are
listed at the end of this page.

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
runs in two locks, its first two arms and then its last two, in the sealed order. Arms whose
runs did not count are run again with the workflow's `rerun` input (`spare,both,none`, say),
still in the session's sealed order (PLAN.md 2.9, amended 2026-12-08).


1. Preflight, in a minute: FIS's service-linked role and the session's `ballast-fis` role
   exist, the serve-gpu pool exists, can launch spot and has a ready node class, and for an
   arm with the spare, the on-demand G quota has room for it. Without the first, run
   47528920372 replayed two full hours before FIS refused the notice. Then set the arm:
   Karpenter with or without its interruption queue, the spare on or off. An arm without the
   spare deletes its deployment outright: Helm leaves one behind when the arm before failed.
2. Wait for the cluster to settle: one scaled replica ready, on a spot node, the spare ready
   if the arm has one and no spare pod at all if it has none, nothing scaling. A scaled replica that started on demand (spot was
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

## From bundles to the table

Each arm's bundle (`reclaim-<run>-<arm>`, an artifact of the reclaim workflow) holds the
cluster's events and Karpenter's log, with the account's names in them, so it is not
committed. `ballast reclaim extract <dir>` reduces every bundle under `<dir>` to one line of
`results/reclaim.jsonl`, recomputing the recovery from the raw records so that every run is
read by the same code, and `ballast report` makes the README's table from that file. A run
that was not a reclaim is a line too, with its reasons, and is counted in the table, as is a
reclaim that was not the arm it claims to be (a spare ready in an arm without one). A p95
that no request reached (more than 5% failed) is stored as null and shown as inf.

## The runs so far

| Run | Session | Arm | Reclaim | What happened |
|---|---|---|---|---|
| 47472150676 | 1 | spare | no | the scaled replica was on demand; no spot node to take |
| 47472150676 | 1 | handler | no | the same, and the replay stopped on a dropped connection (since fixed) |
| 47528920372 | 1 | spare | no | FIS refused: its service-linked role did not exist (since created) |
| 47528920372 | 1 | handler | no | the same |
| 47593661579 | 1 | spare | yes | |
| 47593661579 | 1 | handler | yes | |
| 47643066317 | 1 | none | yes | AWS reclaimed the replacement spot node too (unplanned, kept) |
| 47643066317 | 1 | both | yes | |
| 47668183401 | 2 | handler | yes | |
| 47668183401 | 2 | spare | no | never started: no on-demand g6.xlarge in us-east-1 for the spare in 25 minutes |
| 47962524230 | 2 | both | no | never started: no on-demand g6.xlarge for the spare in 25 minutes, again |
| 47962524230 | 2 | none | yes, not counted | the failed both arm's spare outlived it (Helm diffs against the last release that succeeded), got a node 6 minutes before the notice and was ready 302 s after it, so the arm ran with a spare |
| 47988853563 | 2 | spare | no | run again; never started: no on-demand g6.xlarge for the spare in 25 minutes, a third time |
| 47988853563 | 2 | both | no | run again; never started, the same |
| 47988853563 | 2 | none | yes | run again, with no spare. EC2 had neither spot nor on-demand g6.xlarge for the replacement until 50 minutes after the notice, so capacity never came back within the run |
| 49051638465 | 2 | spare | yes | run again; the spare found an on-demand g6.xlarge |
| 49051638465 | 2 | both | yes | run again; the same |

The last run's close failed too: the spare's node claim, never launched, held its node class
past Karpenter's uninstall, and the instance profile Karpenter made for that class kept the
node role, so `terraform destroy` could not delete the role. The deadline run reaped the
cluster at the lock's expiry; `ballast teardown sweep` now removes such a profile
(docs/deploy.md).

The three arms were run again in one lock on 2026-12-08 (`rerun=spare,both,none`); the close
was clean. The none arm counts: a reclaim when the region is short of the machine is part of
what the arm costs. Session 2's spare and both arms still have no counted run, for want of an
on-demand g6.xlarge in us-east-1 on three tries across two days.

From 2026-12-08 the spare may run on a g6.2xlarge, the same L4 with twice the host, when EC2 has
no on-demand g6.xlarge (PLAN.md 2.9, amended that day). The scaled replicas always ask for the
g6.xlarge by name. A run that used the larger machine shows it in `instance_types` in
results/reclaim.jsonl, and the table's caption names it.

The first lock after that change (session open run 48214262671, 2026-12-09) never reached an
arm. For the hour the open waits, EC2 had no g6.xlarge in us-east-1a, 1b or 1c, spot or on
demand, for the standing scaled replica. The open failed and its close was clean.

The next lock (session open run 49048936574, 2026-12-13) ran both arms, and its close was clean.
Both spares found an on-demand g6.xlarge, so the g6.2xlarge was not used and the caption does
not name it. Every arm now has the two counted reclaims the plan asks for.
