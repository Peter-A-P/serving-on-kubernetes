# Plan: Same Answers, One Server Left On

**Written:** 2026-11-07, before the first line of code. **Status (2026-12-30):** built and measured;
the results are in the README, and what is left is in CLAUDE.md.
**Build:** four weeks of evenings and weekends plus one of slack, after a week-zero of
paperwork that costs nothing; the weeks in section 6 are relative, not dated, and start when
the plan is approved. **Package:** `ballast`. **Repository:** `serving-on-kubernetes`.
**Fed by:** 06 (the fine-tuned 2B and 7B extractors, their published formats, the 705
post-cutoff test filings, the grader, the closed-loop client, the vLLM settings and the
break-even arithmetic), 16 (the fine-tuned Gemma 4 E2B form reader and its test pages, as a
stretch), 17 and 09 (two ONNX tree scorers and their measured latencies), 03 (the gate's
`outcomes_file` adapter decides whether a serving configuration still gives the same
answers), 04 (every call goes through `boundary`, so every request is in one ledger).
**Feeds:** any later project that serves a model: the Helm chart, the Terraform, the replay
client, the cold-start numbers and the teardown check are written to be reused.

06 measured what one rented card costs per extraction when it is kept busy, and found the
volume at which owning the model pays. This project asks the next question, the one an
operations team asks: real traffic is not a steady queue. It rises and falls through the day
and arrives in bursts, so a card is either idle and paid for, or full and late. This project
replays a real production LLM traffic trace against the portfolio's own models on a
Kubernetes cluster that scales itself, and measures what that costs per correct answer, how
fast it recovers when a server is taken away, how long a new server takes to start, and
whether the answers stay the same under load. The comparison every number is read against is
the simplest thing that could work: one well-sized machine left on.

---

## 1. What this produces

The one-liner: *Real traffic comes in bursts, so a model server is either idle and paid for or
full and late. This project replays a public production trace against small models the
portfolio already trained, on a cluster that scales itself and on one machine left on, and
measures the cost of each correct answer, the latency a user sees, the minutes a new server
takes, and whether the answers change when the servers are busy.*

The numbers a stranger can check:

| Number | What it shows |
|---|---|
| **Cost per 1,000 correct extractions** under the replayed trace, for four configurations: one always-on GPU machine (A), a fixed pool of replicas (B), replicas and nodes that scale with the queue (C), and the same with scale-to-zero (D); 95% intervals from a block bootstrap over five-minute windows of the replay | The headline: what each way of running the model costs for an answer that is right, not for a token. A configuration that is cheaper per token and loses accuracy is shown losing |
| **Latency a user sees**: p50, p95 and p99 seconds from send to last token, and the share of requests inside the stated target (p95 within 4.95 s, the p99 06 measured for the API the small model replaces), per configuration and trace window, with intervals | Whether the cheap configuration is also an acceptable one; the trade-off the cost number alone hides |
| **Same answers**: the share of answers byte-identical to the unloaded reference run, and the paired field-accuracy delta through the 03 gate, at concurrency 1, 8, 32 and 64 and under the replay, with vLLM's default kernels and with its batch-invariant mode, plus the throughput the invariant mode costs | The literal title: does batching under load change what the model says, by how much, and is that inside the gate's margin; what reproducible answers cost in throughput |
| **Cold start, taken apart**: seconds from "scale up" to the first correct answer, split into node provisioning, image pull, weight fetch, load to GPU and first token, for four cache arms (weights from the Hugging Face hub, from S3 in region, from a pre-built EBS snapshot, and baked into a machine image); at least ten cold starts per arm, median and interval | Where the minutes go, and which cache removes them; the number that decides whether scaling up in time is possible at all |
| **Spot reclaim**: seconds to full capacity again, requests failed and requests retried, and the latency during recovery, after a planned node termination, with and without an interruption handler that drains on the two-minute notice, and with and without one warm spare | What a cheap spot node costs when it is taken away; whether the handler is worth its complexity |
| **The break-even traffic shape**: cost per correct answer for A against C at three thinning levels of the same trace (peak-to-mean held, mean rate scaled), with the crossing rate and its interval | The Rule C number: below what traffic does one machine left on beat Kubernetes, and above what does the cluster pay for itself |
| **Engines on one card**: requests a second inside the latency target, at the same inputs, for vLLM, Triton Inference Server with its vLLM backend, and TensorRT-LLM where it builds, with intervals | Whether the engine with the most configuration buys enough to be worth it on a 2B model |
| **The tree scorers**: p50 and p99 and cost per million scores for 09's and 17's ONNX scorers on ONNX Runtime on CPU and on Triton's FIL backend on the GPU | Whether a GPU or a cluster is warranted for a model that scores in microseconds; expected not |
| **Reproducible from nothing**: minutes from `terraform apply` to the first correct answer, and the count of billable resources tagged to the project after `terraform destroy` (the target is zero), checked by a script against the AWS APIs | That the cluster can be rebuilt by a stranger with one command, and that it was really torn down |

Every number carries its interval, every price its date, every latency the machine it was
measured on. Nothing timed is reported from the laptop.

## 2. Design decisions

### 2.1 What is new here, and what 06 already published

06 published, and this project cites rather than re-measures: the accuracy of every
fine-tune and every quantised format (AWQ, GPTQ, GGUF), the closed-loop throughput of vLLM and
llama.cpp on an A40 and an RTX A5000 at concurrency 1 to 64, the break-even volume for one
card rented all month, and the finding that llama.cpp serves one caller well and many badly.

New here: open-loop traffic with real arrival times; more than one replica and more than one
node; a scaler that adds and removes them; cold starts; spot reclaims; answer identity under
load; engines beyond vLLM; and cost per correct answer rather than per call. The L4 is
measured as a single card again only because the cluster runs on L4s (g6.xlarge), and every
cluster number has to be read against a single-machine number on the same card; that row is
labelled as the baseline for this project, not as a correction to 06.

### 2.2 The models and the inputs

| Model | Where from | Role |
|---|---|---|
| 06's 2B, bf16 (`Peter-A-P/smallprint-2b`, a Gemma E2B fine-tune) | Hugging Face, public since 2026-10-03 | The headline model: 06's cheapest model that matches the frontier on fields |
| 06's 7B, GPTQ (`Peter-A-P/smallprint-7b-gptq`, an OLMo 3 7B fine-tune) | Hugging Face | The second size, to show whether the conclusions hold when the model is heavier; first to drop after the vision arm |
| 16's Gemma 4 E2B form reader, fine-tuned | Hugging Face (`Peter-A-P/legible-2b-*`, found published 2026-11-07; which checkpoint is chosen when the stretch is reached) | Stretch: a vision model, whose prompts are images and whose cold start carries a vision tower |
| 09's and 17's ONNX tree scorers | Their repositories and release assets | The scorer rows only |

The requests are 06's own 705 post-cutoff test filings, with 06's zero-shot prompt, at
temperature 0, graded by 06's grader. Graded inputs are what make "per correct answer"
possible: the trace supplies when requests arrive and nothing else.

### 2.3 Real traffic: a public trace, thinned, replayed in real time

The trace is Microsoft's Azure LLM inference trace (`AzurePublicDataset`). It records, for
every request to a production LLM service, the arrival time, the number of context tokens and
the number of generated tokens, and no prompt text. The 2023 trace (one hour each of a coding
and a conversation service, from the Splitwise paper) is CC BY 4.0 on its own page; the 2024
trace (a week, May 10 to 19, from the DynamoLLM paper) is under the repository's licence,
which the repository lists as CC BY 4.0 for data; the LICENSE file was read on 2026-11-07 and
is the CC BY 4.0 legal code, and the 2024 page says the data is licensed under it (quoted in
`docs/data.md`).

- **Arrivals from the trace, inputs from 06.** Each arrival in the trace becomes one request,
  drawn from 06's test filings by a keyed hash of its timestamp, so the same replay sends the
  same filings in the same order. The trace's token counts are not used to pick the filing:
  06's prompts are 2 to 6 thousand tokens, longer than most of the trace's, and matching
  lengths would need inputs this project cannot grade. The README states it in the table's
  caption: real timing, the portfolio's own work.
- **Thinned, not compressed.** The trace's peak rate is far above what three L4s serve. Each
  arrival is kept with probability p, which scales the mean rate and keeps the shape of the
  bursts; time is never compressed, because cold starts and scaling delays happen in real
  seconds and a replay at ten times speed would make every scaler look slow. The thinning
  factor is printed beside every number, and a test checks that the thinned inter-arrival
  distribution matches the original's shape (a two-sample test on rescaled gaps). Amended
  2026-11-07: rescaled gaps are kept exactly only for a Poisson process. Thinning any point
  process drives it towards Poisson, so the trace's sub-second clumps are mostly broken up;
  what thinning keeps is the rate profile at the minute scale the scaler answers. The shape
  report measures both (`ballast trace shape`), so the loss is a number in `docs/data.md`.
- **Three windows, chosen by seed before the first run.** From the 2024 week of the code
  service (decided 2026-11-07 from the hourly counts: its quietest hour runs at 2.5 requests
  a second and its busiest at 83.6, a ratio of 33; the conversation service's are 21.0 and
  74.8, under 4, which leaves scale-to-zero nothing to win and a scaler little to do): the busiest hour,
  an hour that ramps from quiet to busy, and a quiet night hour (where scale-to-zero has
  something to win). The seed and the chosen windows are committed before the first
  measured run, as 09's regime schedule was sealed, so a window cannot be picked after seeing
  which configuration it flatters. The rules (`ballast/trace/windows.py`, rules version 1,
  2026-11-07): busiest is the hour with most arrivals; ramp is drawn by seed from the top
  tenth of hours by last-quarter to first-quarter arrivals, among hours whose last quarter
  runs at or above the median hourly rate (a fixed doubling was tried first and no hour of
  the week meets it: the steepest climbs 1.9 times within itself); quiet is drawn by seed
  from the lowest tenth of hours. The sealed file carries a digest and the trace's checksum,
  and the replay refuses anything else. If the 2024 licence had failed, the 2023 hours would
  have been used; it did not (section 3).

### 2.4 Cost per correct answer, decided by the 03 gate

Every served answer is graded by 06's grader. A configuration's cost is the cluster's billed
cost over the replay window (instances, control plane, storage and addresses from the dated
price file, not an estimate from utilisation), divided by the correct extractions it
returned, where a request that failed or timed out counts as an answer that was not correct.
The 03 gate then compares each configuration's outcomes against the unloaded reference run
over the same filings, with 06's one-point margin on the lower bound: a configuration that
saves money and loses more than a point is reported as rejected, with what it saved and what
it lost.

Amended 2026-12-25, when the gate was first run (`ballast/gate.py`). "06's one-point margin" ran
two of 06's rules together: its gate allows three points on each of the fifteen fields (one
point would need 3,559 items by the gate's own power screen; there are 705 filings), and its
one point is on mean field accuracy, the rule a format ships by. A row must now clear both, so
nothing is loosened. The gate pairs one outcome per filing, and a replay asks about a filing up
to dozens of times, so one request per filing is drawn by seed: counting them all would treat
repeats as independent, and a majority would hide failures. The one-point rule reads every
request. The gate is 03's v0.1.0, run from its own checkout (`tools/gate.sh`).

### 2.5 Same answers, literally

At temperature 0 a model is expected to say the same thing twice. Under load it may not: a
batch of 32 sums numbers in a different order from a batch of one, and in bf16 that can flip
a near-tie token. vLLM has a batch-invariant mode (`VLLM_BATCH_INVARIANT=1`, documented as
supported on NVIDIA GPUs of compute capability 8.0 and above, which includes the L4's 8.9;
checked 2026-11-07) that removes this at a throughput cost. Both are measured: the share of
answers that differ from the unloaded reference, the field accuracy of the differing ones,
and the throughput the invariant mode gives up. Whichever is used for the headline is stated;
the default is the one a team would deploy.

Amended 2026-12-19, **run on the session's g6.xlarge, not a rented card.** The same-answers
runs and the unloaded reference are a closed loop over all 705 filings (`ballast closed`,
`replay.mode: closed` in the chart): one request at a time for the reference, 8, 32 and 64 at
once for the rest, each with the default kernels (`values-eks-a.yaml`) and the batch-invariant
ones (`values-eks-a-invariant.yaml`). They run as a Job in a session beside configuration A's
one on-demand L4, which is the card every headline number is measured on, so the table needs
no second machine, image or account, and no claim that a rented L4 behaves as EC2's does.
Identity is read against the concurrency-1 run with the same kernels; the replay's answers are
read against the default concurrency-1 run, which is also the gate's unloaded reference (2.4).

### 2.6 The four configurations

| | Configuration | What scales | Why it is here |
|---|---|---|---|
| A | One always-on g6.xlarge (one L4), vLLM, no Kubernetes | Nothing | The simplest thing that could work, and 06's model of a deployment; every other row is read against it |
| B | EKS, a fixed pool of three replicas on three g6.xlarge | Nothing | Kubernetes' own overhead, with no scaling to help or hurt |
| C | EKS, replicas scaled on the vLLM queue (`vllm:num_requests_waiting` through Prometheus and KEDA), nodes added and removed by Karpenter from a spot pool with an on-demand fallback | Replicas and nodes | The configuration this project exists to measure |
| D | C with a minimum of zero replicas and zero GPU nodes | Down to nothing | Whether paying nothing in the quiet hour is worth the first request's wait |

Amended 2026-11-22, **how D wakes from zero.** With no replica there is no vLLM queue for
KEDA to read, and a request sent to a Service with no endpoints fails at once, so D as first
written could not wake. D therefore puts the **KEDA HTTP add-on** (chart 0.16.0) in front of
the server: the replay client sends to its interceptor, which holds each request while the
deployment has no ready replica and tells KEDA, through an `external-push` trigger on the same
ScaledObject, to activate it. The add-on only wakes the deployment: its concurrency target is
set far above anything a replay sends, so from one replica up the vLLM queue trigger decides,
with C's frozen thresholds. The interceptor sets no deadline of its own; the replay's timeout
decides when a held request has failed, so a cold start longer than the timeout shows up as
failed answers in D's row, which is the cost D is there to measure. The interceptor is one
extra hop on every D request, warm or cold; its overhead is reported beside D's latency, read
from requests D serves warm against the same requests under C. Checked on k3d against the
mock: from zero replicas, 136 requests of the quiet window at p 0.5, none failed (development,
not reported).

Amended 2026-12-19, **A runs in the session's cluster, and is costed as one machine.** A is
served by the same chart as the others, one replica pinned to one on-demand g6.xlarge with no
scaler (`values-eks-a.yaml`), and the replay client reaches it from the system node as it
reaches B, C and D. Its cost is that one machine's, with its disk and address: no control
plane and no system nodes, since a machine left on needs neither. A separate EC2 machine
with its own driver, runtime and copy of the image would serve the same vLLM container on
the same card, and would be a second deployment path built and debugged for one row. What A's
row then carries that a bare machine would not is the pod network's one hop, well under a
millisecond against latencies of seconds; the README says so. C and D take their weights from
the Hugging Face hub, the default the scaler was tuned against (a 17-minute cold start in
docs/tuning.md), not the baked image that halved the cold start (2.8): the thresholds are
frozen for that default, and a baked-image C is a further row only if the budget allows.

C's scaling thresholds are set on the k3d mock in week 1 and then frozen before the first
measured replay, so the scaler is not tuned on the windows it is scored on.
Amended 2026-11-22: **tuned at the end of week 2, not week 1, and still frozen before the first
measured replay.** A mock whose service time is invented would freeze invented thresholds.
In week 2 the mock's service time is fitted to the L4's measured curve (prefill and decode
time against batch size, from the engine table), and the thresholds are tuned on k3d against
that mock, replaying trace hours outside the three sealed windows (the replay refuses a sealed
hour for tuning). The result goes to `seal/scaler.json` before week 3's first measured replay;
`tests/test_chart.py` and the CI amendment check (built in week 1) hold it from then on.
Amended 2026-12-03, after the first GPU session (development replays of 06's 2B on one L4,
docs/mock.md), three changes, each decided before any tuning ran:

- **C scales on requests running per replica**, with the waiting queue as a second trigger.
  vLLM runs up to 64 requests at once, so `vllm:num_requests_waiting` is zero until a replica
  is full: at about 2 requests a second the L4 had 11 in flight, none waiting, and latency
  already 30% above unloaded. The HPA takes the larger of the two triggers' counts. Both
  thresholds are in the seal.
- **The tuning goal is relative to the card.** The reported target stays p95 within 4.95 s,
  the API's p99 that 06 measured, and every configuration is reported against it. On an L4 it
  cannot be met even unloaded (p95 5.7 s, 62% of requests within 4.95 s, at about 21 ms a
  token for 210-token answers), which is itself a finding the README states. The scaler is
  tuned to the cheapest thresholds (fewest replica-hours) that keep p95 send-to-last-token
  within 1.25 times the L4's unloaded p95, 7.1 s, on each tuning hour.
- **Searched in simulation, confirmed on k3d.** Each tuning replay is a real hour, so a search
  on k3d alone would try only a handful of settings. The search runs in a small simulation of
  the fitted mock and of KEDA's and the HPA's rules (`ballast/tune/`, tested); the chosen
  thresholds are then replayed on k3d over the three tuning hours, and the seal is written only
  if k3d agrees with the simulation. The tuning hours are in `tune/windows.json`
  (docs/data.md).

### 2.7 Kubernetes: EKS for the measured sessions, k3d for development, never the VPS

- **EKS** (US$0.10 an hour per cluster on standard support, checked 2026-11-07) for every
  measured session, created and destroyed by Terraform each time. A self-built k3s control
  plane would save that fee and lose Karpenter's node provisioning from spot, which is half
  of configuration C; the fee for about 70 cluster-hours is US$7.
- **k3d on the laptop** for development: the Helm chart, the scaler, the replay client and
  Prometheus all run against a CPU mock server that speaks vLLM's OpenAI-compatible API and
  exports vLLM's queue metric with a configurable service time. Nothing timed is reported from
  it; it exists so that GPU hours are spent measuring, not debugging YAML.
- **Not the shared 8 GB VPS**, which serves 04's gateway and 07's demo; a cluster crash there
  takes two live demos with it.
- **Not RunPod as a Kubernetes node.** A RunPod pod is a container, not a machine; it cannot
  run a kubelet or a k3s agent as a real node (no documented support for privileged
  containers or the inbound ports a node needs). A community Virtual Kubelet provider can
  present RunPod as a virtual node, which places pods but cannot be autoscaled or reclaimed the
  way a node is, so it cannot carry configurations C and D (checked 2026-11-07). RunPod is used
  for single-card development in week 2 only.
- **In AWS, on the account 09 already runs**, region ca-central-1 first (09's region; g6.xlarge
  spot about US$0.40 to 0.51 an hour against US$0.89 on demand, with a high reclaim rate, read
  from third-party trackers on 2026-11-07), us-east-1 as the fallback if spot capacity is not
  there (about US$0.35 to 0.45 spot, US$0.80 on demand). Public subnets only: no NAT gateway,
  no load balancer, because both bill by the hour whether used or not; the replay client runs
  inside the cluster.
  Amended 2026-11-19: **us-east-1 first.** AWS refused all four quota requests on 2026-11-07
  with its standard reply for a new account (G and VT quota is 0.0 in us-east-1 for both spot
  and on demand, read 2026-11-19); the appeal asks for one region only, the cheaper one, so
  the Terraform defaults to us-east-1 and ca-central-1 stays allowed. Until the quota is
  granted, sessions run on CPU nodes against the mock (standard quota 16 vCPU), which tests
  the session machinery on real AWS and is never reported. The system node group (Karpenter,
  KEDA, Prometheus, the replay client) is a managed node group on demand, not a Karpenter
  pool: Karpenter cannot run on nodes it provisions, and a spot reclaim of the node holding
  the replay client would end the replay rather than measure a reclaim.
  Amended 2026-11-26: AWS raised **on-demand G and VT to 8 vCPU in us-east-1** on 2026-11-24
  (two g6.xlarge at once); spot G and VT is still 0. GPU sessions can start on demand. Three
  replicas (configuration B, and C's maxReplicas) need 12 vCPU, so they wait on the spot
  request or a further on-demand increase; the scaler is not frozen until that is settled.
  Amended 2026-12-02: settled. AWS raised **spot G and VT to 8 vCPU in us-east-1** on
  2026-12-01, on appeal (asked 12, granted 8). With 8 on demand that is four g6.xlarge in all:
  the serve-gpu pool's three nodes fit as two on spot and the third on demand when spot is
  full, B and C keep three replicas, and the reclaim experiment runs on real spot nodes.
- **If AWS refuses the GPU quota in both regions**, the same sessions run on GKE (same L4
  card), then on AKS (nearest card, its own baseline), before anything is simulated; the order
  and what changes are in section 9.

### 2.8 Cold start, and the caches that shorten it

A cold start is timed from the scaler's decision to the first correct answer, and logged as
five intervals: node ready, image pulled, weights present, model loaded, first token. Four
arms differ only in where the weights come from: the Hugging Face hub (the default a tutorial
uses), S3 in the same region, an EBS volume restored from a snapshot, and a machine image with
the weights and the container image baked in. At least ten cold starts per arm. The finding
expected is that the weight fetch and the image pull, not the GPU, dominate, which is why the
caches are arms rather than an optimisation applied quietly.

### 2.9 The spot reclaim, on our schedule

A real spot reclaim cannot be scheduled, so it is simulated by the one thing AWS lets you do:
terminate a node mid-replay, at times fixed in the sealed schedule, and in a second set of
runs send the node the same two-minute interruption signal the handler listens for (AWS Fault
Injection Service supports sending spot interruptions; to confirm in week 0, otherwise the
handler's drain is triggered directly and the README says so). Four arms: no handler and no
spare, handler only, spare only, both. Real reclaims during measured runs are recorded and
reported, never dropped.

Amended 2026-12-05, before the first reclaim run, and sealed in `seal/reclaim.json`:

- **The notice is Fault Injection Service's** in every arm
  (`aws:ec2:send-spot-instance-interruptions`, two minutes, then AWS reclaims the instance),
  not a plain termination: the arms then differ only in who listens. The week-0 check was not
  done; the bootstrap gained the permission on 2026-12-04.
- **Configuration C on the ramp hour at p 0.03**, the thinning the scaler was tuned at, and
  the notice 1,200 s into the replay, to the oldest ready spot node of the serve-gpu pool that
  holds a scaled replica. With none (spot full, every replica on demand), the run is kept and
  reported but is not a reclaim. The busiest hour was set aside: it misses the latency target
  with no reclaim at all, so recovery could not be told from overload.
- **The handler is Karpenter's own** (its interruption queue); off is Karpenter without it.
- **The warm spare is one more ready replica outside the scaler**, on an on-demand node so
  the reclaim cannot take it, behind the same Service; the scaler's query leaves it out.
- **Two runs an arm**, in two sessions, each session running the four arms once in an order
  drawn from a seed. Failures and latency are compared over the 900 s before and after the
  notice.

Amended 2026-12-05, after the first two runs (session 1, part 1; nothing in the seal changes):
neither was a reclaim. The standing scaled replica had been placed on an on-demand node when
the session opened (spot was full then; spot nodes launched without trouble an hour later),
and the scaler did not hold a second, spot, replica at 1,200 s, so the sealed rule found no
node. Settling now also wants the scaled replica on spot, and moves it once if it is not (its
node claim is deleted; Karpenter places it again, spot first); if it lands on demand a second
time, spot is full and the run goes ahead as not a reclaim. The two runs are kept and reported
as not reclaims, and part 1 is run again. The second run also ended early: a connection the
server dropped reached the replay client as httpx's own error rather than the gateway's, and
stopped the replay; it is now a failed request like any other.

The second attempt at part 1 (run 47528920372) settled as intended, the scaled replica on spot
in both arms, and replayed the hour with no failure in either, but neither was a reclaim
again: FIS refused to start the experiment because its service-linked role did not exist in
the account and the GitHub role may not create it. The bootstrap now creates it; `ballast
reclaim kill` writes `kill.json` with the failure when the notice cannot be sent, and the arm
fails. These two runs are also kept and reported as not reclaims, and part 1 is run a third
time.

Amended 2026-12-08, after session 2's two parts (nothing in the seal changes): three of its
four arms did not give a run that counts. The spare arm (run 47668183401) and the both arm
(run 47962524230) never started: EC2 had no on-demand g6.xlarge in us-east-1 for the spare
in the 25 minutes the arm waits, so no traffic was sent. The none arm after the failed both
arm was a reclaim but ran with a spare: Helm diffs an upgrade against the last release that
succeeded, so the spare the failed arm created survived `spare.enabled=false`, found a node
before the notice and was ready 302 s after it. An arm without the spare now deletes its
deployment and will not settle while a spare pod exists. All three are kept as records and
listed, not counted. Session 2's spare, both and none arms are run again, in that sealed
order, in later locks; the reclaim table carries whatever has been run.

Amended 2026-12-08, after those three were run again in one lock (run 47988853563; nothing in
the seal changes): the none arm counted, and the spare and both arms never started for want
of an on-demand g6.xlarge, a third time on two days. **The spare may now run on a g6.2xlarge**:
the serve-gpu pool offers it beside the g6.xlarge, the spare asks only for on demand, and
Karpenter takes the cheaper g6.xlarge when EC2 has one. The g6.2xlarge has the same single
L4 and twice the host's CPU and memory, and the spare's work is to answer requests while the
scaled replicas recover, which the GPU decides; the caption names the machine whenever a run
used it. Every scaled replica, in every configuration, asks for the g6.xlarge by name, so
nothing measured elsewhere moves. The pool's CPU limit rises from 12 to 20 to hold three
g6.xlarge and a g6.2xlarge; with no spare, three replicas still reach only 12. Session 2's
spare and both arms are run again.

### 2.10 The tree scorers, briefly and on purpose

09's scorer decides in 0.56 ms at p99 on CPU, and 17's in single-digit milliseconds with its
fetch. They are served on ONNX Runtime on a CPU node and on Triton's FIL backend on the GPU
node (FIL accepts XGBoost's JSON and binary formats and LightGBM's text format; checked
2026-11-07), at 09's measured rates. This is one table and one paragraph, and it is in the
plan because a reader who has just watched a GPU cluster autoscale should be told plainly
which models do not need one.

Amended 2026-12-29, **before anything here was timed.** (1) FIL does not read ONNX, so the same
trees are written in XGBoost's JSON (`ballast/scorers/models.py`), and a served model whose
scores differ from ONNX Runtime's by more than 09's own 1e-4 is refused, not timed. (2) The
rows are drawn by seed from each model's own split thresholds rather than from the projects'
synthetic transactions: a tree's work depends only on which way its splits go, and a stranger
can regenerate them. No accuracy is claimed. (3) ONNX Runtime runs inside the caller, as 09
runs it, and Triton is a server, so a third arm, the same FIL models on the GPU machine's CPU,
shows what the server itself costs. (4) Batches of 1, 64, 1,024 and 16,384 rows, and 131,072 on
the card: one row is what 09's stream sends, the largest is the most the card can be made to
look like. (5) These calls do not go through the gateway, which carries chat requests only.

### 2.11 Out of scope, on purpose

- Training or fine-tuning anything: every model is one the portfolio already published.
- Models above 8B, multi-GPU tensor parallelism, and a model that does not fit one L4.
- A standing cluster, a public endpoint, or traffic from real users: the cluster exists only
  while a session is measuring, and the demo is a static page of results.
- Comparing cloud providers: one cloud, the one 09 already runs on.
- Speculative decoding, disaggregated prefill and decode, and other serving research: named in
  section 12 so the door stays open.

### 2.12 The engines on one card

Added 2026-12-29, before any engine was run; until then the design was one line of section 1 and
a row of section 6. vLLM 0.30.0, Triton 2.74.0 with its vLLM backend (vLLM 0.31.0, the nearest
NVIDIA ships) and TensorRT-LLM 1.3.0 serve the 2B on a g6.xlarge, closed loop, through the
gateway. The method is in `docs/engines.md`; what changed from the plan:

- **On the session's g6.xlarge, not a RunPod L4**, so the numbers sit beside the replays' on the
  same machine and the same way of starting a server.
- **At 1, 2, 4, 8 and 64 in flight, not 1 to 64 by eights.** The same-answers runs put vLLM inside
  the target for 97% of requests at one in flight and 1% at eight, so the rate inside the
  target is decided below eight.
- **A fixed third of the filings at each level up to eight**, the same for every engine, and all
  705 at 64.
- **One prompt check before each run's clock**: the engines tokenise the chat template in their
  own code, and a run whose server counts a different prompt length is refused.
- **Triton's vLLM gets 0.8 of the card, not 0.9** (amended 2026-12-30, before any Triton result):
  Triton holds 3.2 GiB of its own, and vLLM would not start on 0.9.
- **TensorRT-LLM runs with FlashInfer attention** (amended 2026-12-30, before any TensorRT-LLM
  result): its default stops on an L4 at this model's 512-wide attention heads.

## 3. Data

| Source | Size | What it gives | Access and terms |
|---|---|---|---|
| Azure LLM inference trace 2023 (`AzurePublicDataset`, `AzureLLMInferenceDataset2023.md`) | Two one-hour CSVs (code, conversation) | Arrival time, context tokens, generated tokens per request; no prompt text | Public on GitHub; CC BY 4.0 stated on the page. Attributed in the README; not redistributed; the loader fetches and checks a checksum |
| Azure LLM inference trace 2024 (`AzureLLMInferenceDataset2024.md`) | One week, May 10 to 19 2024, code and conversation | The same fields over a week: daily rise and fall, the night trough | Public on GitHub; CC BY 4.0, confirmed 2026-11-07 against the repository's LICENSE file and quoted in `docs/data.md`. Downloads are release assets (code 692 MB, conversation 1.1 GB); the loader pins both checksums |
| 06's post-cutoff test filings and the zero-shot prompt (`Peter-A-P/smallprint-sec-extraction`) | 705 filings | The requests, and the answers they are graded against | Public dataset repository with its datasheet; the filings are SEC public records |
| 06's fine-tunes (`smallprint-2b`, `smallprint-7b-gptq`) | About 10 GB and 5 GB | The models served | Public on Hugging Face; licences as on their cards |
| 16's form reader and test pages | Stretch | A vision model | Only if 16 has published the weights by week 0; otherwise the row says "not run" and why |
| 09's and 17's ONNX scorers and a sample of their synthetic inputs | Small | The scorer rows | The portfolio's own public repositories |

Nothing raw is committed. Loaders fetch, verify checksums and write a manifest; `docs/data.md`
quotes every licence before the first fetch.

## 4. Methods and architecture

### How a measured session runs

1. `ballast session open` checks the budget file, writes a session lock with an expiry (six
   hours), and runs `terraform apply` from GitHub Actions with a short-lived role (OIDC, no
   stored AWS keys; the laptop's network inspects TLS and is not used to drive AWS).
2. Terraform builds the VPC (public subnets only), EKS, the Karpenter node pools (g6.xlarge
   spot with on-demand fallback; one small CPU pool for Prometheus, the replay client and the
   scorers), the ECR images, the S3 weight bucket and the EBS snapshots for the cache arms,
   every resource tagged `project=ballast`.
3. Helm installs the chart: the vLLM or Triton deployment for the configuration, KEDA with its
   Prometheus trigger, the node termination handler when the arm needs it, Prometheus.
4. The replay client, inside the cluster, sends the window's arrivals open-loop at their
   trace times (thinned), streams every response, and writes one record per request: send
   time, first token, last token, status, retries, answer bytes, node and replica.
5. The grader grades the answers; the report joins the records to the billed resources over
   the window from the dated price file and writes the outcomes for the gate.
6. `ballast session close` runs `terraform destroy`, then `ballast teardown check`, which lists
   every resource tagged `project=ballast` across EC2, EKS, EBS, ECR, S3 (other than the
   results bucket), Elastic IPs and load balancers, and fails if any billable one is left. An
   hourly GitHub Actions job runs the same check and destroys anything tagged whose session
   lock has expired. Amended 2026-11-07, as built (`ballast/session.py`): the check sorts
   what it finds into **hourly** (instances, EKS clusters, EBS volumes, Elastic IPs, NAT
   gateways, load balancers), which must be zero after every session, and **kept** (the
   weight bucket, EBS snapshots, ECR repositories, machine images), which are the cache arms
   section 7 budgets a month of storage for and would otherwise be rebuilt every session;
   kept resources are listed every time and must be zero at the end of the project
   (`teardown check --final`). A resource is the project's by its tag or by the cluster
   tags Kubernetes and Karpenter add, so a node launched without the project tag still
   fails the check. A failed check leaves the lock in place so the watchdog reaps on expiry.

### Package layout

```
ballast/
  trace/       fetch.py (Azure trace loaders, checksums), thin.py (Bernoulli thinning, the
               shape test), windows.py (the sealed window choice), mapping.py (arrival to filing
               by keyed hash)
  requests/    filings.py (06's test set and prompt, read from its dataset repository),
               pages.py (16's pages, stretch), grade.py (06's grader, imported, not copied)
  replay/      client.py (open loop, streamed, at trace times; refuses retries; one record per
               request), closed.py (06's closed loop, for the single-card engine table), mock.py
               (the CPU mock server with vLLM's API and queue metric)
  deploy/      helm/ (the chart: vllm, triton, keda trigger, termination handler, prometheus),
               terraform/ (vpc, eks, karpenter, ecr, s3, snapshots, budgets, tags), images/
               (Dockerfiles for each cache arm)
  coldstart/   timeline.py (the five intervals from Kubernetes events and server logs), arms.py
  reclaim/     schedule.py (sealed kill times), inject.py (terminate or send the interruption
               signal), recovery.py (time to full capacity, failed and retried requests)
  cost/        prices.py (dated price files, read from the AWS price list API on run day),
               billed.py (resources up during a window, by tag, from the session record),
               per_correct.py
  scorers/     models.py (the two scorers, the ONNX to XGBoost conversion, the rows), bench.py
  engines.py   the engine table's levels, prompt check, extraction and table
  gate/        outcome files and specs for the 03 gate
  report/      tables, the cost-latency frontier, the cold-start bars, the recovery chart,
               the break-even curve, the site's JSON
  session.py   open, close, teardown check, the expiry watchdog
  cli.py       ballast trace fetch | windows seal | replay | coldstart | reclaim | scorers bench
               | grade | cost | gate | report | site | session open | session close | teardown check
tests/
docs/          architecture.md, data.md, deploy.md (how to reproduce, from an empty AWS account),
               coldstart.md, reclaim.md, engines.md, cost.md, rejected.md
site/          the static results page, built by ballast site
```

### Tests that matter

- **The thinning test**: thinning a synthetic Poisson burst train keeps the shape of the gaps
  (two-sample test on rescaled gaps) and keeps the expected share of arrivals, by seed.
- **The open-loop test**: against the mock, requests leave at their scheduled times whatever
  the server's latency (a slow server must not slow the sender; the closed-loop test from 06
  inverted), and a retried request is refused and counted.
- **The mapping test**: the same window maps to the same filings in the same order, and no
  filing outside the test set can be drawn.
- **The cost test**: a session record with known resources and a known price file gives a
  known cost; a resource without a price stops the report rather than costing zero.
- **The teardown test**: against moto (a local AWS mock), a tagged resource left behind fails
  the check, and an expired lock triggers destroy.
- **The cold-start timeline test**: Kubernetes events and server logs from a recorded start
  give the five intervals in order, and a missing event fails rather than reads zero.
- **The gate round-trip**: outcome files written here are accepted by 03's adapter and
  refused when two sides graded different filings.
- **The scaler freeze**: the KEDA thresholds in the chart equal the ones committed before the
  first measured replay; a change fails CI unless the plan is amended in the same commit.

## 5. Interfaces with the rest of the portfolio

| Project | What crosses the line |
|---|---|
| 06 | Models, test filings, prompt and grader, imported from its published packages and repositories; its closed-loop client is the single-card method; its break-even arithmetic is extended to a time-varying load. Nothing in 06 is changed |
| 03 | The `outcomes_file` adapter: each configuration against the unloaded reference, 06's one-point margin |
| 04 | Every request to a served model goes through `boundary` as an `openai_compat` provider flagged `self_hosted`, as 06's did, so latency and cost are in one ledger; retries off |
| 09, 17 | The ONNX scorers for the scorer table; nothing back |
| 16 | The vision stretch, if its weights are published |

## 6. Week by week

| Week | Built | Done when |
|---|---|---|
| 0 (paperwork, no spend) | Service-quota requests in ca-central-1 and us-east-1 for G and VT spot (16 vCPU) and on-demand (8 vCPU); both default to zero on AWS (checked 2026-11-07). The 2024 trace's licence read and quoted. Whether 16's weights are published. Whether Fault Injection Service sends spot interruptions to EKS nodes in the region. AWS budget and alarms for the project tag | Quotas granted or a fallback chosen (section 9); `docs/data.md` with the licences quoted |
| 1 (laptop, CPU, free) | Package skeleton with ruff, mypy strict, pytest and CI; trace loaders, thinning, the sealed window choice, the mapping; the open-loop replay client and the mock server; the Helm chart with KEDA and Prometheus on k3d; the Terraform for the whole stack with `terraform plan` clean; the session lock, the teardown check and the hourly watchdog tested against moto; the scaler freeze checks (amended 2026-11-22: the tuning moves to week 2) | A thinned window replays end to end on k3d against the mock and writes graded-shaped records; the windows are committed |
| 2 (one rented L4, RunPod; the engine and scorer tables moved to an EKS session, 2.12) | The engine table: vLLM, Triton with the vLLM backend, and TensorRT-LLM's PyTorch backend for the 2B, timeboxed to six hours (its Gemma 4 support is in a documentation pull request not confirmed merged on 2026-11-07); the same-answers table at concurrency 1 to 64, default and batch-invariant, through the gate; the scorer table on CPU and FIL; the cache-arm images built; the mock fitted to the L4's curve and the scaler tuned on unsealed hours and frozen (amended 2026-11-22) | Engine, same-answers and scorer tables filled with intervals; `seal/scaler.json` committed |
| 3 (EKS sessions) | First `terraform apply`; reproducible-from-nothing time; cold starts, ten per cache arm; configuration A and B replays of the three windows | The cold-start table; rows A and B of the headline; teardown check green after every session |
| 4 (EKS sessions) | Configurations C and D on the three windows; the reclaim runs, four arms; repeats of A and C on the busiest window; A and C at three thinning levels for the break-even curve; the gate on every configuration; report, site at serving.peterparker.ca, `docs/rejected.md`, `v0.1.0`, repository public, the status flip logged on peterparker.ca | Every number in section 1 in the README with its interval; zero tagged resources left |
| 5 | Slack | |

First to drop if behind: the vision stretch, then TensorRT-LLM (Triton's vLLM backend keeps
the Triton row), then the 7B, then the us-east-1 comparison, then the repeats of B and D, then
the quiet-hour window for configuration D (D is then measured on the ramp window only, and the
README says so). None is in the definition of done. Not droppable: the trace replay of the 2B
under A, B and C on at least two windows, cost per correct answer through the gate, the
same-answers table, cold start with at least two cache arms, one reclaim arm against no
handler, the break-even curve at two thinning levels, and the teardown check.

## 7. Cost

Prices as of 2026-11-07: g6.xlarge (one NVIDIA L4, 4 vCPU, 16 GB) spot in ca-central-1 about
US$0.40 to 0.51 an hour and on demand US$0.89, in us-east-1 about US$0.35 to 0.45 spot and
US$0.80 on demand (third-party spot trackers, to be read again from `describe-spot-price-
history` on run day and written to the dated price file); EKS US$0.10 per cluster-hour on
standard support (AWS pricing page); RunPod single cards from US$0.27 to 0.50 an hour as 16
and 17 recorded in October. No model vendor is called.

| Item | Basis | US$ | CA$ |
|---|---|---:|---:|
| Single-card development (week 2) | About 25 hours of a RunPod L4 or 24 GB card: engines, same-answers runs at four concurrencies over 705 filings twice, the scorer table, image builds | 10 | 14 |
| GPU nodes in the measured sessions (weeks 3 and 4) | About 70 g6.xlarge node-hours: replays of four configurations over three windows with repeats (about 36), cold starts (about 6), reclaims (about 10), break-even levels (about 12), slack (about 6); three quarters at spot US$0.45, a quarter on demand at US$0.89 | 40 | 54 |
| EKS control plane | About 70 cluster-hours at US$0.10 | 7 | 9 |
| CPU nodes | Two small spot nodes for Prometheus, the replay client and the scorers, about 70 hours | 8 | 11 |
| Storage | EBS volumes and snapshots for the cache arms, ECR images (CUDA images are large), S3 weights and results, about one month | 8 | 11 |
| Public IPv4 addresses and data transfer | Hourly address charges for the nodes; results out | 4 | 5 |
| Left running by mistake (16 lost US$15 to idle pods) | The watchdog from week 1; a reserve of | 10 | 14 |
| Results site | Azure Static Web Apps free tier | 0 | 0 |
| **Total** | | **87** | **118** |

**Estimate CA$118; range CA$75 to 150.** The low end is all spot in us-east-1 with fewer
repeats (about US$55); the high end is half the node-hours on demand when spot capacity is
missing, and 100 node-hours (about US$110). **Hard cap CA$150** (US$111; raised to CA$189, US$140,
on 2026-12-19, below): an AWS budget on the `project=ballast` tag alerts at 50, 80 and 100
percent, and `ballast session open` refuses to start a session when the tagged spend plus the
session's estimate would pass the cap. **Teardown rule:** no cluster outlives its session; the lock expires after six
hours and the hourly job destroys whatever is tagged and unlocked. Leaving three GPU nodes up
for a week on demand would cost about US$450, three times the cap, which is why the rule is
code and not a habit.

If the GPU node-hours run over, the order in section 6 is the order of what goes. Actual spend
is recorded next to this estimate when the bills arrive, never by editing the estimate.

Amended 2026-12-19: **the cap is raised to CA$189 (US$140), and counted for the whole
project.** Cost Explorer on 2026-12-19 showed US$49.93 tagged since November (before tax),
almost all of it the cold-start and reclaim sessions, which ran over their share of the
estimate on failed opens when EC2 had no g6.xlarge. What is left to run (the four
configurations on three windows with repeats, the break-even levels, the single-card week 2
tables, storage kept until the end, and reruns when capacity fails) comes to about US$70 at
the rates those sessions showed, US$55 to 90, which the old cap's US$61 remaining would not
cover without dropping rows section 6 keeps. The cap is raised by about US$30 rather than the
order in section 6 applied early. Second, `ballast session open` counted only the month's
tagged spend, so on the first of a month the count began again from zero, which a project
cap cannot allow; it now counts tagged spend from 2026-11-01 to the day it runs. The AWS
budget stays monthly: it is the email alert, the second line; the refusal in code is the
first.

## 8. Handover and reuse

`ballast` v0.1.0 at the end of week 4. What another project takes: the Helm chart (any
OpenAI-compatible server behind a queue-depth scaler), the Terraform (an EKS cluster with
spot GPU nodes that is built and destroyed per session, with the teardown check), the
open-loop replay client and the trace loaders (any model, any trace with arrival times), the
cold-start timeline, and the cost-per-correct-answer report given any grader. `docs/deploy.md`
reproduces every number from an empty AWS account with the quotas named.

## 9. Risks

| Risk | Handling |
|---|---|
| **GPU quota is zero** on the account for G and VT, both spot and on demand, and a request can be refused (Vertex refused three in September) | Requested in week 0 in two regions, small (16 and 8 vCPU); filed 2026-11-07. **If both are refused, the cluster moves cloud, not to a simulation**, in this order: (1) **GKE on Google Cloud**: the same L4 card (G2 machines), so the week-2 single-card baseline still applies; one zonal cluster's management fee is covered by GKE's free-tier credit; nodes scale through GKE's cluster autoscaler on a spot node pool in place of Karpenter, KEDA unchanged; GPU quota also starts at zero there, so it is requested as soon as AWS refuses. (2) **AKS on Azure**: Azure offers no L4, so it runs on the nearest card it has (T4 or A10) and every Azure number is read against a single-card baseline re-measured on that card, never against the L4's; N-series quota starts at zero too. On both, a spot node gets about 30 seconds' notice rather than AWS's two minutes, which shortens what the interruption handler can drain and is stated beside the reclaim table. The Terraform's cluster and node-pool modules are the only cloud-specific parts (section 12). Only if all three refuse does configuration C run on CPU nodes with the mock's service time fitted to the L4's measured curve, labelled as simulated. The README names the cloud the numbers came from and why |
| **RunPod cannot be a node** | Settled in the design (2.7): RunPod is for single-card development only |
| **TensorRT-LLM does not build** (2026-12-29: release 1.3.0 lists the 2B's architecture as supported, so the risk is now that it does not start on this card) for the Gemma-based 2B (support for Gemma 4 is in an unconfirmed documentation pull request; engines are tied to GPU model and version) | Timeboxed to six hours; Triton with its vLLM backend keeps a Triton row; the failure, with the error, is a candidate for `docs/rejected.md` |
| **The trace has no prompts** | By design: arrivals from the trace, inputs from 06's graded filings, stated in the caption (2.3) |
| **The trace's peak is far beyond three L4s** | Thinning with the factor printed; the shape test; time never compressed |
| **Spot reclaims spoil timed runs** (ca-central-1's g6 reclaim rate is listed above 20 percent; 09's first spot window died on day two) | Windows are one hour; a run with an unplanned reclaim is kept and reported, and repeated once; the planned reclaims are separate runs; on-demand fallback in the node pool |
| **Cold start measures the download** | That is the finding, so the caches are arms (2.8) |
| **The scaler is tuned on the windows it is scored on** | Tuned on the mock, frozen, tested in CI (4, tests) |
| **Hidden hourly charges**: NAT gateway, load balancers, idle volumes, public addresses | Public subnets, no NAT, no load balancer, the teardown check lists volumes and addresses; prices of every resource in the dated price file |
| **A cluster left running** | Session lock with expiry; hourly watchdog; budget; `session open` refuses past the cap (7) |
| **16's weights are not published** | The vision arm is a stretch and first to drop |
| **The laptop's network inspects TLS** | Terraform and the sessions run from GitHub Actions with OIDC; Actions minutes are limited while the repository is private (03 ran out mid-run in September), so sessions are dispatched sparingly and the repository flips public with its first result |
| **The VPS is tempting** | Never: it serves two live demos (2.7) |
| **OneDrive locks a virtual environment** | Development runs one repository at a time; Terraform state lives in S3, not in the OneDrive folder |
| **Employer boundary (Rule G)** | Public models, a public trace and public SEC filings; no internal architecture, configuration or code. Not near 09's or 10's subject matter beyond reusing two public scorers |

## 10. Candidates for the rejected approach

1. **Kubernetes autoscaling beats one well-sized machine left on.** Configuration C against A,
   paired over the same windows, at three thinning levels. Expected: at the trace's mean rate
   thinned to what three L4s serve, A wins on cost per correct answer, because a cold start of
   minutes forces C to keep a warm replica through every lull; C wins only above a crossing
   rate the curve states, and only with the baked-image cache. If C wins everywhere, the
   README says so and the plan's expectation is printed beside it.
2. **Scale-to-zero saves money on a service someone is waiting for.** D against C on the quiet
   window. Expected: it saves most of the night's cost and fails the latency target for the
   first requests after every quiet spell by a cold start's length; worth it only for a batch
   service, and the number says by how much.
3. **A GPU for a tree model.** Triton FIL on the L4 against ONNX Runtime on a CPU node, for
   09's and 17's scorers at 09's rates. Expected: the CPU is cheaper per million scores by an
   order of magnitude and as fast at p99 for single requests; the GPU wins only at batch sizes
   09 never sees.
4. **Batch-invariant mode is free.** Expected: it costs a measurable share of throughput, and
   the default mode changes a small share of answers without moving field accuracy outside
   the gate's margin, so the default is what ships and the README says what that means for
   anyone who needs the same answer twice.

Amended 2026-12-25, **how the crossing in 1 is read** (`ballast/breakeven.py`), written before A
has run at p 0.01 and 0.003: the ratio of C's cost per 1,000 correct to A's, on the busiest
hour, joined by straight lines on log-log axes between the levels run; the crossing is the rate
above which C stays the cheaper up to the highest level. It is never extrapolated: if A is the
cheaper at the highest level, the result is that there is no crossing in the range run. The
interval is a paired block bootstrap, one draw of five-minute windows for both configurations.

Whichever produces the clearest evidence becomes `docs/rejected.md`.

## 11. Definition of done

- [x] Trace licences quoted in `docs/data.md`; windows sealed by seed before the first measured run
- [x] The 2B replayed under configurations A, B and C on at least two windows (D and the third window unless dropped), open loop, thinned, at real time
- [x] Cost per 1,000 correct extractions per configuration, from billed resources and dated prices, with block-bootstrap intervals
- [x] Latency p50, p95, p99 and the share inside the target, per configuration and window
- [x] The 03 gate on every configuration against the unloaded reference, 06's margin
- [x] The same-answers table: identity and paired accuracy at four concurrencies, default and batch-invariant, with the throughput cost
- [x] The cold-start table, five intervals, at least two cache arms, ten starts each
- [x] The reclaim table: at least the handler against no handler
- [x] The break-even curve, A against C, with the crossing rate and its interval (2026-12-26: no crossing between 0.25 and 2.49 requests a second; A is the cheaper at all three levels)
- [x] The engine table on one L4; the scorer table on CPU and GPU (2026-12-30)
- [ ] Minutes from `terraform apply` to the first correct answer; zero billable tagged resources after every session, checked
- [ ] `docs/deploy.md` reproduces it from an empty account
- [ ] serving.peterparker.ca live with the results page
- [x] One rejected approach documented with evidence (`docs/rejected.md`): candidate 1, 2026-12-29
- [ ] Repository public, `v0.1.0` tagged, the status flip logged on peterparker.ca

## 12. Deferred

| Deferred | Kept so the door stays open |
|---|---|
| Speculative decoding and disaggregated prefill and decode | The engine table takes a new row; the replay client and grader do not change |
| A standing public endpoint | The chart and Terraform are the endpoint; only the session rule stops it standing |
| A second cloud (GKE or AKS) as a comparison | The Terraform is one module per concern; the cluster module is the only one that is AWS-specific. GKE and AKS are already the fallbacks if AWS refuses its GPU quota (section 9); a side-by-side comparison of clouds stays out of scope |
| Multi-GPU and models above one card | The node pool takes an instance type; the chart takes a tensor-parallel size |
| A Go load generator at higher rates | The record shape is the interface; any client that writes it is reportable |
| Serving 07's or 13's models | Any OpenAI-compatible server with a grader fits the same session |

## 13. Name

**Same Answers, One Server Left On.** Settled 2026-12-26. It names both halves: the answers
are checked, and the servers are counted. The working title was "Same Answers, a Tenth of the
Servers", with the rule that the name would change if the break-even curve said something other
than a tenth. It did: one machine left on gave the cheaper correct answer at every level run,
0.25 to 2.49 requests a second, with no crossing. The name claims cost at those levels only,
not latency and not higher traffic.
Repository `serving-on-kubernetes`, package `ballast` (the
weight that keeps a ship steady as the load changes), results page `serving.peterparker.ca`.
