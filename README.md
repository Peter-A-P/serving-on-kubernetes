# Same Answers, a Tenth of the Servers

Real traffic comes in bursts, so a model server is either idle and paid for or full and late.
This project replays a public production trace against small models that were already
trained and published, on a cluster that scales itself and on one machine left on, and
measures the cost of each correct answer, the latency a user sees, the minutes a new server
takes, and whether the answers change when the servers are busy.

Most serving benchmarks send a steady stream of requests to one server and report tokens a
second. Production traffic does not look like that: it rises through the day, falls at night
and arrives in bursts. This project takes the arrival times from Microsoft's public Azure LLM
inference trace, sends real, graded extraction requests at those times to a small fine-tuned
model on Kubernetes, and counts what each configuration costs per answer that is actually
right. The comparison every number is read against is the simplest thing that could work:
one well-sized GPU machine left on.

## Result

Nothing is measured yet. The plan was written before the first line of code
([PLAN.md](PLAN.md)); these are the tables the build fills, by `ballast report`.

**What a correct answer costs under real traffic.** The 2B extractor, the trace's arrivals
thinned to the cluster's size and replayed in real time; 95% intervals from a block bootstrap
over five-minute windows; latency target p95 within 4.95 s.

| Configuration | Trace window | Cost per 1,000 correct (US$) | p50 (s) | p95 (s) | p99 (s) | Inside target | Gate vs unloaded |
|---|---|---|---|---|---|---|---|
| A, one machine left on | busiest hour | | | | | | |
| B, three fixed replicas | busiest hour | | | | | | |
| C, replicas and nodes scaled on the queue | busiest hour | | | | | | |
| D, C with scale-to-zero | busiest hour | | | | | | |
| A, B, C, D | ramp hour | | | | | | |
| A, B, C, D | quiet hour | | | | | | |

**Same answers under load.** Share of answers identical to the unloaded run, and the paired
field-accuracy delta, at temperature 0.

| Mode | Concurrency | Answers identical | Field accuracy delta | Requests a second |
|---|---|---|---|---|
| vLLM default | 1, 8, 32, 64 | | | |
| vLLM batch-invariant | 1, 8, 32, 64 | | | |

**Where a cold start's minutes go.** Ten starts per arm, median and interval, seconds.

| Weights from | Node ready | Image pulled | Weights present | Loaded | First token | Total |
|---|---|---|---|---|---|---|
| Hugging Face hub | | | | | | |
| S3 in region | | | | | | |
| EBS snapshot | | | | | | |
| Baked machine image | | | | | | |

**When a spot node is taken away**, **when one machine beats the cluster** (the break-even
traffic curve), **the engines on one card** and **the tree scorers on CPU and GPU** follow in
the same shape, each with its interval, its machine and its price date.

## What this does not do

It does not train anything: every model served here was fine-tuned and published by an earlier
project. It does not serve real users or run a standing endpoint; the cluster exists while a
measurement runs and is destroyed after, and the teardown is checked. The trace supplies when
requests arrive, not what they say: the requests are graded SEC filings, so "correct" means
something, and the caption of every table says so. It does not compare clouds, and it does not
claim that Kubernetes is the answer: the first comparison is against one machine left on, and
the plan names in advance the result that would say the machine wins.

## How it works

A replay client inside the cluster sends the trace's arrivals, thinned to the cluster's size,
at their real times, to an OpenAI-compatible model server behind the portfolio's gateway. Four
configurations run the same windows: one machine, a fixed pool, a pool scaled on the server's
queue with nodes added from spot, and the same scaled to zero. Every answer is graded, every
billed resource is priced from a dated price file, and the release gate decides whether a
cheaper configuration still gives the same answers. The cluster is built and destroyed by
Terraform for every session. The design, the trace handling, the cold-start and reclaim
experiments and the cost arithmetic are in [PLAN.md](PLAN.md); the figures are in
[docs/architecture.md](docs/architecture.md).

## Part of a portfolio

One of eighteen projects on [peterparker.ca](https://peterparker.ca), each of which ends in a
measured result a stranger can reproduce from its repository with one command. This one serves
the models from
[Frontier Quality at a Fraction of the Bill](https://github.com/Peter-A-P/fraction-of-the-bill),
routes every call through
[Inside the Boundary, On the Record](https://github.com/Peter-A-P/compliant-ai-gateway), and
runs its paired comparisons through
[AI Release Gate](https://github.com/Peter-A-P/ai-release-gate).

## How this was built

The design, the methodology and the judgement calls are Peter Parker's. AI coding assistants
were used for implementation. Every number in this repository is reproducible with one command,
and the plan was written before the first line of code so that the result could not be shaped
to fit.

The trace data is from Microsoft's AzurePublicDataset (Azure LLM inference traces), used under
its CC BY 4.0 licence.
