# Deploying: the bootstrap, the kept resources and a session

Everything that bills by the hour is built and destroyed by GitHub Actions, through a role it
assumes with OIDC. Nothing here is run against AWS from the laptop: its network inspects TLS
(PLAN.md section 9), and no AWS keys are stored anywhere (CLAUDE.md).

Three Terraform roots under `deploy/terraform/`, each with its own state:

| Root | Built by | Lives | Holds |
|---|---|---|---|
| `bootstrap/` | the account owner, once, from CloudShell | the whole project and after | the state bucket (Terraform state and the session lock), the results bucket, GitHub's OIDC provider and the `ballast-github` role, the budget on the project tag |
| `kept/` | GitHub Actions | until the end of the project (`teardown check --final`) | the cache arms: the weight bucket, the ECR repositories |
| `session/` | GitHub Actions | one session, six hours at most | the VPC, EKS, the system node group, Karpenter and its node pools |

## 1. The bootstrap (once, by hand)

From AWS CloudShell in us-east-1, signed in as the account owner. CloudShell has the AWS CLI
and credentials already; it does not have Terraform, so install it into the home directory,
which persists between CloudShell sessions:

```
mkdir -p ~/bin && cd ~/bin
curl -sLO https://releases.hashicorp.com/terraform/1.16.3/terraform_1.16.3_linux_amd64.zip
unzip -o terraform_1.16.3_linux_amd64.zip terraform && rm terraform_1.16.3_linux_amd64.zip
export PATH=~/bin:$PATH && terraform version
```

Upload the four `.tf` files and `.terraform.lock.hcl` from `deploy/terraform/bootstrap/`
(CloudShell: Actions, Upload file) into `~/ballast-bootstrap/`, then:

```
cd ~/ballast-bootstrap
terraform init
terraform apply -var alert_email=YOU@EXAMPLE.COM
```

If the apply fails with `EntityAlreadyExists` on the OIDC provider, another project already
made GitHub's provider in this account; add `-var create_github_oidc_provider=false` and
apply again.

The role trusts the repository by GitHub's immutable OIDC subject (owner@id/name@id, the
default for this repository), not by its name; a fork or a copy needs its own value of
`github_repository`, read with `gh api repos/OWNER/NAME/actions/oidc/customization/sub`.

CloudShell's home directory holds 1 GB, less than the AWS provider needs; before `terraform
init`, `export TF_DATA_DIR=/tmp/tf-bootstrap` (again in every new CloudShell tab).

The apply prints `role_arn`, `state_bucket` and `results_bucket`. Then move the bootstrap's
own state into the state bucket it just made, so it is not only in CloudShell's home
directory:

```
cat > backend.tf <<EOF
terraform {
  backend "s3" {
    bucket       = "$(terraform output -raw state_bucket)"
    key          = "bootstrap/terraform.tfstate"
    region       = "us-east-1"
    use_lockfile = true
  }
}
EOF
terraform init -migrate-state -force-copy
```

**Applying a change to the bootstrap later** (the role's permissions grow with the project:
Fault Injection Service for the reclaim runs was added on 2026-12-04, and FIS's
service-linked role, which the GitHub role may not create, on 2026-12-05). In CloudShell, upload
the changed `github.tf` over the old one in `~/ballast-bootstrap/`, then:

```
cd ~/ballast-bootstrap
export PATH=~/bin:$PATH TF_DATA_DIR=/tmp/tf-bootstrap
terraform init
terraform plan -var alert_email=YOU@EXAMPLE.COM   # expect what the change says, e.g. one role to add
terraform apply -var alert_email=YOU@EXAMPLE.COM
```

Pass the same `-var` values as the first apply (and `create_github_oidc_provider=false` if it
was needed), or the plan will want to change them too.

## 2. GitHub repository secrets and variable

The repository is public, so its Actions logs are too. The three values that carry the AWS
account ID are **secrets** (Settings, Secrets and variables, Actions), which GitHub masks in
every log; none of them grants anything on its own, since the role trusts only this
repository's `main` and its `aws` environment. Every `configure-aws-credentials` step also sets
`mask-aws-account-id`, so the account ID is masked wherever an ARN prints it later in a job.

| Secret | Value |
|---|---|
| `AWS_ROLE_ARN` | `role_arn` from the bootstrap |
| `BALLAST_STATE_BUCKET` | `state_bucket` |
| `BALLAST_RESULTS_BUCKET` | `results_bucket` |

| Variable | Value |
|---|---|
| `AWS_REGION` | `us-east-1` |

And an **environment** named `aws` (Settings, Environments). The role trusts workflows on
`main` and jobs in that environment, nothing else.

## 3. The cost allocation tag

The budget and `ballast session open` both read spend by the tag `project=ballast`. AWS only
counts a tag once it is activated as a cost allocation tag, and only offers a tag for
activation after it has appeared on a billed resource. So after the first session:
Billing, Cost allocation tags, select `project`, Activate (or re-apply the bootstrap with
`-var activate_cost_tag=true`). Until then the budget refusal sees zero spend; the first
sessions are CPU-only and cost under a dollar each, which is why that order is acceptable.

What the project has cost so far: Actions, `spend`, Run workflow (`ballast session spend`). The
log shows the tagged cost by month and service. The one-day artifact also lists the untagged
cost in the services a session uses: EKS's control plane and public IPv4 addresses carry no
resource tag, and other projects may share those services, so that figure is an upper bound on
what the tag missed. Both are before tax, and Cost Explorer lags by up to a day.

## 4. The kept resources (once)

Actions, `kept`, Run workflow, action `apply`. It makes the ECR repository for the CPU image
(the mock server and the replay client; the engines' repositories are added as week 2 builds
them) and the S3 weight bucket. At the end of the project the same workflow with action `destroy` and the confirmation text removes them and
runs `ballast teardown check --final`, which must be clean.

## 5. A session

Actions, `session`, Run workflow:

- **open**: `ballast session open` takes the lock, or refuses (exit 2) when a session is live
  or the project's tagged spend since 2026-11-01 plus the estimate would pass the cap; the CPU image is built
  and pushed once per commit; `terraform apply` builds the VPC, EKS and Karpenter's AWS side;
  `deploy/eks/up.sh` installs Karpenter and its node pools, Prometheus, KEDA and the chart.
  If any step after the lock fails, the same job empties and destroys what it built and
  runs the check.
- **close**: `deploy/eks/down.sh` deletes the chart and Karpenter's node pools and waits for
  every node Karpenter launched to go (they are not in Terraform's state), `ballast teardown
  sweep` deletes any idle network interface the VPC CNI left in the VPC (one held a subnet
  and failed a destroy on 2026-11-28) and any instance profile Karpenter left holding its
  node role (a node class waiting on a NodeClaim that never launched outlived Karpenter on
  2026-12-06, and its profile failed the destroy on the role), `terraform destroy` removes the rest (with one more
  sweep and a second try if it fails), and `ballast session close` runs the teardown check: it drops
  the lock only if nothing hourly is left, and otherwise fails, keeps the lock, and leaves
  the leftovers to the watchdog on expiry.

The **watchdog** (`watchdog.yml`) runs at 17 minutes past every hour once `AWS_REGION` is
set. With no live lock it deletes every hourly resource tagged to the project (or carrying the
cluster tags Kubernetes and Karpenter add) through the AWS APIs, and sweeps idle interfaces.
GitHub runs scheduled workflows late or skips them when busy (on 2026-12-05 the hourly run
came at 01:50, 10:46 and 19:17 UTC, and a session whose lock expired at 19:41 ran on until it
was closed by hand at 00:15), so `session open` also dispatches **`deadline.yml`** the moment
it takes the lock: it waits until two minutes past that lock's expiry and runs the same reap,
which does nothing if the session was closed or another is live. A close whose teardown check
is clean (and an open that undid itself cleanly) cancels that session's deadline runs, found by
their name, `deadline <session id>`, so no runner sleeps for a session that is over; a close
that keeps the lock leaves its deadline to reap at expiry.
The check also lists **residue**: the project's VPCs and interfaces, which cost nothing but
block the next destroy; it must be zero only at the end of the project. It never touches the kept
caches.

A CPU session (`values-eks-mock.yaml`) runs the mock server on Karpenter's `serve-cpu` pool,
scaled by KEDA, which tests every part of the session on real AWS for well under a dollar an
hour. Nothing timed in such a session is reported. A GPU session is section 8.

What a CPU session costs, a rough estimate written 2026-11-19 from list prices as last known
(EKS from PLAN.md 2.7; the instance prices not re-read today; the dated price file
`ballast cost` writes on run day replaces this): EKS control
plane US$0.10/h, two t3.large system nodes about US$0.083/h each (one is full with the cluster's own
parts, so the replay client needs the second), up to four small serving nodes on
spot at a few cents each, public IPv4 addresses US$0.005/h each. About US$0.35 to 0.45 an
hour; a three-hour session under US$1.50, which is the workflow's default estimate.

## 6. A replay

The replay client runs as a Job beside the server (`templates/replay-job.yaml`), from the same
CPU image as the mock, with the sealed windows' arrivals inside it (`seal/arrivals.npz`,
docs/data.md) and 06's filings, fetched at their pinned revision and checked against their
sha256 when the image is built, so the Job downloads nothing. `backoffLimit: 0`: a restarted Job would be a second replay into the first one's
queue. On EKS it runs on the on-demand system node and writes its three files to
`s3://<results bucket>/runs/<run>/` through a Pod Identity role that can do nothing else
(`deploy/terraform/session/replay.tf`).

On EKS, inside an open session: Actions, `replay`, with the window, p and environment. It
refuses without a live lock, refuses `limit_s` on a measured run, and keeps the files as a
workflow artifact as well as in S3.

A measured replay of a configuration: `values` is `values-eks-a.yaml`, `-b`, `-c` or `-d`
(PLAN.md 2.6), and `install` upgrades the chart to it first, so the four share one session.
The replay then waits for the configuration's starting state: the fixed replicas ready (A,
B), the scaler's floor of one ready (C), or no replica and no GPU node left (D, after KEDA's
five-minute cooldown and Karpenter's minute). Every replay first checks that the server's
rollout has finished and refuses otherwise.

That check exists because of one run that is not reported. In session 5b on 2026-12-25 the
install to A timed out after 30 minutes: Karpenter took about 25 minutes to buy an on-demand
g6.xlarge, and C's spot pod kept serving until the A pod was ready. The next replay, A on the
busiest at p 0.003 (run 51788337333), started anyway and spent its first half hour on C's spot
pod. Its node ledger shows it. It measured neither configuration, so `extract` was never run
on it. It is rerun in a later session. Through the whole job, `deploy/eks/ledger.sh`
writes every node and server pod every 15 seconds to `nodes.jsonl`, kept beside the run's
records; the cost of the window is read from it, not estimated.

`mode: closed` runs every test filing once instead of a window (`ballast closed`): one at a
time is the unloaded reference, and `concurrency` 8, 32 and 64 are the same-answers runs. The
kernels are the server's: install `values-eks-a-invariant.yaml` for vLLM's batch-invariant
mode, `values-eks-a.yaml` for the default.

What the window cost is read from the ledger and the dated price file. On the run day:
Actions, `prices`, with `since` at or before the first replay's start; the artifact is
`prices/<date>.json`, committed. Then, with the replay artifacts downloaded:

```
uv run ballast extract <run dir>... --prices prices/<date>.json
uv run ballast report
```

`extract` grades each request with 06's grader and costs the hour (`ballast/cost.py`,
`ballast/headline.py`) into `results/replays/<run>.json`, and a closed run into
`results/closed/<run>.json` (`ballast/answers.py`, no prices needed); `report` fills the
README.

A new or repeated replay changes what the release gate is asked, so its headline row goes blank,
and a test fails, until the gate has decided again. With a checkout of
[ai-release-gate](https://github.com/Peter-A-P/ai-release-gate) at `v0.1.0`, after
`uv sync --frozen --extra gate` in it:

```
bash tools/gate.sh <that checkout>
uv run ballast report
```

It writes `results/gate/ledger.jsonl`, one decision a row, each naming the files it was made on
by their hash; `uv run ballast gate-export --out <dir>` rebuilds those files from the records.

### Driving a whole session from the laptop

`tools/drive_session.sh` opens a session, runs a list of replays in order and always closes,
touching only `gh` (AWS stays in Actions). Each line of `PLAN` is
`CONF WINDOW VALUES INSTALL P [MODE CONC]`; it skips any replay the lock could not cover (an
hour and a quarter each, with its install, inside the session's hours less 20 minutes).
`tools/awake.ps1` keeps Windows from sleeping while it runs: a laptop that slept for seven
hours in session 5 let the lock expire with the cluster up. Example, the A reruns:

```
ESTIMATE=4 HOURS=5 OPEN_VALUES=values-eks-a.yaml PURPOSE="Measured: break-even, A at p 0.01 and 0.003 on the busiest" \
PLAN="A busiest values-eks-a.yaml false 0.01
A busiest values-eks-a.yaml false 0.003" \
powershell -File tools/awake.ps1 tools/drive_session.sh > s7.log 2>&1
```

The first try at this session, on 2026-12-25 (open run 51842349638), ran no replay. EC2 refused an
on-demand g6.xlarge eight times in three zones over 26 minutes, and the node it then sold was still
pulling the server's image when the install's 30-minute wait ran out. The open undid itself and
the teardown check was clean. The wait was raised to 50 minutes and the lock to five hours (a lock
costs nothing, since the driver closes when the replays end).

The second try the same evening (open run 51850599293) also ran no replay. EC2 refused nine times
and sold nothing, and the open still gave up at 30 minutes, because the chart's own
`progressDeadlineSeconds` was 1800. It is now 3000, and a test holds it to the install's wait.
Both tries could ask only zones a, b and c, where the cluster had subnets. It now has one in every
zone EKS allows, up to five, which adds d and f in us-east-1.

The third try (open run 51863471584) got its g6.xlarge within minutes, in us-east-1c, and ran both
replays. So the five zones have opened, run and closed a session, but it is not shown that they
or the longer wait are what fixed it: EC2 had a machine in a zone the first two also asked.

Look for `CLOSE FAILED` in the log; if it appears, run the watchdog by hand and close again
before anything else.

On k3d, for development:

```
helm template ballast deploy/helm/ballast -n ballast -f deploy/helm/ballast/values-k3d.yaml \
  --show-only templates/replay-job.yaml --set replay.enabled=true --set replay.runName=k3d-1 \
  --set replay.configuration=dev --set replay.window=ramp --set replay.p=0.1 \
  --set replay.limitS=300 | kubectl -n ballast apply -f -
kubectl -n ballast logs -f job/replay-k3d-1
```

## 7. Configuration D: waking from zero

D runs the server at `minReplicas: 0` behind the KEDA HTTP add-on, which `up.sh` installs on
k3d and on EKS (chart pinned in `deploy/versions.env`). `zero.enabled` in the values makes the
chart add an `InterceptorRoute` to the server's Service, an `external-push` trigger to the
ScaledObject, and points the replay Job at the interceptor instead of the Service. Open a
session with `values-eks-mock-zero.yaml` (CPU) and replay with the same values file. On k3d,
`helm upgrade ballast deploy/helm/ballast -n ballast -f deploy/helm/ballast/values-k3d-zero.yaml`.
Why it is built this way is in PLAN.md 2.6.

## 8. A GPU session: vLLM on an L4

The account's G and VT quota in us-east-1 is 8 vCPU on demand and 8 on spot (PLAN.md 2.7):
four g6.xlarge in all, of which the `serve-gpu` pool uses three at most.

Open a session with `values: values-eks-l4.yaml` and a larger estimate (a g6.xlarge is about
US$0.80 an hour on demand, US$0.35 to 0.45 on spot, as last read; three hours with the rest of
the session is about US$4). The open:

- copies vLLM's image (`vllm/vllm-openai` v0.30.0, 06's version, pinned by digest in
  `deploy/versions.env`) into the `ballast/vllm` ECR repository, once, with skopeo; every later
  session finds it there. Nodes pull it in-region, never from Docker Hub;
- installs the NVIDIA device plugin, which runs only on GPU nodes;
- starts one vLLM replica of 06's 2B, at the Hugging Face revision pinned in `values.yaml`,
  with 06's command line (`tests/test_vllm_args.py` checks the chart against 06's code).
  Karpenter launches the g6.xlarge for it. The weights come from the Hugging Face hub, the
  cold-start arm a tutorial would use; the other three arms (PLAN.md 2.8) come later.

The chart install waits up to 50 minutes for the replica to be ready: a node, an 8.7 GB image
and about 10 GB of weights. The replay then runs as in section 6, with the same values file.

## 9. A cold-start session

Open a session with `values: values-eks-coldstart.yaml`: the L4 values with no replica, so no
GPU node runs until an arm asks for one. Then run the `coldstart` workflow with the arms, the
starts per round and the rounds per arm (at most three). It bakes first (`deploy/eks/bake.sh`, once per input; the
weights in the kept bucket, the weight snapshot and the baked machine image stay between
sessions as kept resources), applies the arms' node pools (`deploy/eks/coldstart-pools.yaml`),
and runs the arms two at a time. A round is at most 115 minutes and the AWS credentials are
renewed before each one and before the cleanup, because the role's session lasts two hours
and a slow arm does not fit in that. Each bundle lands in the results bucket under
`coldstart/<run id>/<arm>/`; `ballast coldstart table <dir>` prints the intervals. What is
measured and why is in docs/coldstart.md. Close the session as always; the check lists the
snapshot and the machine image as kept, and they must be gone at the end of the project
(`teardown check --final`).

## 10. A reclaim session

Open a session with `values: values-eks-c.yaml` (configuration C on the L4) and a five-hour
lock, then run the `reclaim` workflow with the reclaim session (1 or 2) and the part (1, then
2 in the next lock): two arms, one after another in their sealed order (seal/reclaim.json).
Each arm sets Karpenter's interruption queue and the warm spare, waits for the cluster to
settle, replays the ramp hour and has Fault Injection Service send the sealed spot node its
notice 1,200 s in. Needs the bootstrap's FIS permission (section 1, applied 2026-12-04 or
later). Each run lands in the results bucket under `reclaim/<run id>/<arm>/` and in the run's
artifacts; `ballast reclaim summary <dir>` prints its recovery. What is measured and why is in
docs/reclaim.md.

## 11. The results site (not deployed yet)

Two static pages with no backend, separate from everything above: no AWS session is needed.
`ballast site` fills every number from the README's tables and `results/`, and
`.github/workflows/site.yml` uploads the result on a push to `main` that changes any of them,
once the repository variable `SITE` is `on`. Until then it skips. To look at it locally:

```
uv run ballast site
python -m http.server 8618 -d site/out
```

To put it on serving.peterparker.ca, once:

1. Create an Azure Static Web App, `serving-peterparker-ca` in `rg-portfolio-2`, on the Free
   plan, with no deployment source.
2. Pass its deployment token from the Azure CLI straight into the repository secret
   `AZURE_STATIC_WEB_APPS_API_TOKEN`, never on screen or in a file.
3. Set the repository variable `SITE` to `on` and run the `website` workflow.
4. At Cloudflare, add the CNAME `serving` to the app's own hostname as **DNS only**: a proxied
   record hides the target, and Azure can then neither validate it nor issue the certificate.
5. Add the hostname `serving.peterparker.ca` to the app.
