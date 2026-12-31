# Architecture

The figures behind [PLAN.md](../PLAN.md), drawn before the first line of code so the design
cannot be shaped to fit the result. Three views: the system, how the headline number is
produced, and a cold start taken apart. `ballast site` renders the sections below as the
results site's architecture page.

## The system

![A GitHub Actions session opens a lock and applies Terraform and Helm in AWS; the replay client inside the cluster sends the trace's thinned arrivals through the gateway to the GPU node pool, which the queue-depth scaler grows and shrinks; records go to the results bucket and on to the report; after terraform destroy a teardown check must find zero billable tagged resources.](architecture/system.svg)

The cluster exists only while it measures. A session in GitHub Actions opens a lock with an
expiry and runs Terraform and Helm (`ballast.session`, `deploy/terraform`, `deploy/helm`),
which build the VPC with public subnets only, EKS, the Karpenter node pools, the image
registry and the weight bucket in AWS, every resource tagged `project=ballast`. The public
inputs, Microsoft's Azure LLM inference trace and project 06's test filings and fine-tunes
(`docs/data.md`), feed the replay client (`ballast.replay`), which runs inside the cluster and
sends each thinned arrival at its real time through the portfolio gateway, `boundary`, with
retries off. The gateway streams the call to a vLLM or Triton replica on the GPU node pool,
g6.xlarge spot with an on-demand fallback; the scaler, KEDA reading vLLM's queue through
Prometheus, sets the replica count and Karpenter adds or removes nodes. One record per request
lands in the results bucket, and the report grades, prices and gates the session
(`ballast.report`) for serving.peterparker.ca. After `terraform destroy`, the teardown check
must find no billable resource with the project's tag; an hourly watchdog destroys anything
tagged whose lock has expired.

## How the headline is produced

![A trace window sealed by seed is thinned and mapped by keyed hash to 06's test filings; the same requests go to the four configurations; answers are graded with a failure counted as not correct, the billed resources over the window are priced from a dated file, cost over correct answers gives the headline with a block bootstrap, and the 03 gate compares each configuration with the unloaded run.](architecture/cost-per-correct.svg)

A trace window, the busiest, a ramping or a quiet hour, chosen by seed before any measured run
(`ballast.trace.windows`), is thinned by keeping each arrival with probability p and mapped by
a keyed hash of its timestamp to one of 06's graded test filings (`ballast.trace`). The same
requests go to all four configurations: A, one machine left on; B, three fixed replicas; C,
replicas scaled on the queue with nodes from spot; D, C with scale-to-zero. Every answer is
graded by 06's grader, and a request that failed or timed out counts as not correct. The
machines that were up in the window are priced from the dated price file (`ballast.cost`), and
cost over correct answers, with latency and the share inside the target, is the headline,
bootstrapped over five-minute blocks (`ballast.headline`). The 03 gate then compares
each configuration's outcomes with the unloaded reference run over the same filings,
with a margin of three points a field and one on the mean, before a row is published.

## A cold start taken apart

![From the scaler's decision, a cold start is timed as node ready, image pulled, weights present, model loaded and first token; four cache arms, the Hugging Face hub, S3 in the region, an EBS snapshot and a baked machine image, differ only in where the weights come from.](architecture/cold-start.svg)

From asking for a replica to its first token, a cold start is logged in five
intervals (`ballast.coldstart`): Karpenter launches a g6.xlarge and the node is ready; the
CUDA and server image is pulled from the registry; the weights are present; the model is
loaded onto the L4; and the first token of a test filing's answer comes back. The
weights step is where the four cache arms differ, one arm per run: the Hugging Face hub, S3
in the same region, an EBS volume restored from a snapshot, or a machine image with the
weights and the container image baked in. Each arm is started at least ten times.
