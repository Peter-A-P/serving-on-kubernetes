# Tried and rejected: scaling on Kubernetes to save money

**The idea.** Traffic comes in bursts. A cluster that adds GPU machines when the queue grows and
drops them when it empties should cost less per answer than a machine left on all day. It is
the usual argument for putting a model server on Kubernetes, and PLAN.md section 10 wrote down
in advance what would count against it.

**What was run.** Configuration C (KEDA on vLLM's running requests, Karpenter buying spot first,
one to three g6.xlarge) against configuration A (one g6.xlarge left on), on the busiest hour of
Microsoft's Azure trace in real time, at three traffic levels, with the same 2B model and
graded requests. The scaler was tuned on other hours and frozen before the first measured run.

**What came back** (the README's break-even table, from `results/replays/`):

| Requests a second | A, US$ per 1,000 correct | C, US$ per 1,000 correct | C over A |
|---|---|---|---|
| 2.49 | 0.14 [0.13, 0.14] | 0.39 [0.38, 0.41] | 2.85 |
| 0.85 | 0.40 [0.39, 0.42] | 0.79 [0.76, 0.81] | 1.96 |
| 0.25 | 1.36 [1.29, 1.45] | 1.61 [1.53, 1.72] | 1.18 |

The cluster was dearer at every level, and the gap grew with traffic. The plan expected a
crossing rate above which C wins. None was found up to 2.49 requests a second, and nothing is
claimed beyond it.

**Why.**

- One L4 was never full in the sense that matters for cost. A answered all but 5 of 17,948
  requests at the top level. Extra machines made answers faster, not more numerous, so they
  raised the bill and left the count of correct answers where it was.
- At the lowest level both had one GPU all hour. C's was spot and US$0.13 cheaper, and the
  control plane and system nodes cost US$0.27 (docs/cost.md).
- A new machine takes 378 s to its first token from a baked image and 705 s without one, not
  counting the wait for EC2 to sell it (docs/coldstart.md). The scaler cannot drop below one
  replica without making someone wait that long.

**What it does not say.** Cheaper is not good enough. At 2.49 requests a second A answered 1% of
requests inside the 4.95 s target and C 11%, so neither is a service to put in front of a
person. Three machines always on (B) reached 28% for US$0.45 per 1,000 correct. The result is
about a cluster that serves one small model: a team with a cluster already running for other
reasons has paid the fixed part. It is one hour of one trace, with one or two runs a cell.

## Also rejected

**Scaling to zero for a service someone is waiting for.** On the quiet hour D cost US$1.19
against C's US$1.22 and failed 62 of 404 requests: every one sent in the first ten minutes,
while the first machine started, waited its full 120 s and timed out. On
the ramp it cost US$1.24 against US$1.82 and failed 300 of 2,237. The release gate turned it
down on all three windows.

**vLLM's batch-invariant mode to get the same answer twice.** It gave up 16 to 36% of the
throughput and still matched its own one-at-a-time run on only 99.3 to 99.7% of answers, against
99.0 to 99.4% in the default mode. One caution: the runs record that the setting was asked for,
and nothing but the lost throughput shows that the server used it.

**Reading weights straight from a restored snapshot.** Three times slower than no cache;
docs/coldstart.md has the runs.
