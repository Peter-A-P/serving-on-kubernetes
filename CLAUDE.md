# Working notes for Claude Code

This repository is Same Answers, a Tenth of the Servers (working title), package `ballast`:
replaying a public production LLM traffic trace against small published fine-tunes on a
Kubernetes cluster that scales itself and on one machine left on, and measuring cost per
correct answer, user latency, cold start, recovery from a spot reclaim, and whether answers
change under load. The plan is in [PLAN.md](PLAN.md); the diagrams in
[docs/architecture.md](docs/architecture.md). Status (2026-12-25): built and public; cold start, reclaim, the headline (A to D on three windows) and same answers measured. What is left is in "Where it stands" below.

## Read first

- [README.md](README.md): what this is and, once there are any, the result tables.
- [PLAN.md](PLAN.md): the design. Do not deviate from it silently; if something in it turns
  out wrong, change the plan in the same commit as the code and say why in the commit message.
- `docs/data.md`, `docs/deploy.md`, `docs/coldstart.md`, `docs/reclaim.md`, `docs/engines.md`
  and `docs/cost.md` once they exist.

## Where it stands (2026-12-25)

Update this section whenever a session closes or a piece of work lands, so a new session
starts with the whole picture.

**Measured and committed** (the README tables, all from `ballast report`):

- Cold start, four weight caches, ten starts each (`results/coldstart.jsonl`, docs/coldstart.md).
- Spot reclaim, four arms (`results/reclaim.jsonl`, docs/reclaim.md).
- Headline, busiest, ramp and quiet at p 0.03: A, B, C and D (`results/replays/`). A and C
  have two runs on the busiest. Busiest at p 0.03, cost per 1,000 correct: A US$0.14, C 0.39,
  D 0.43, B 0.45; inside the 4.95 s target: A 1%, C 11%, D 13%, B 28%.
- Break-even, C on the busiest at p 0.01 (US$0.79, 34% inside) and p 0.003 (US$1.61, 69%).
- Same answers, closed loop at concurrency 1, 8, 32 and 64, default and batch-invariant
  kernels (`results/closed/`). Default: 99.0 to 99.4% identical to concurrency 1, accuracy
  unmoved. Batch-invariant was not fully invariant (99.3 to 99.7%) and gave up 16 to 36% of
  throughput; nothing in the run records proves the setting reached the server beyond the
  throughput drop. Worth a line in the write-up and a check of vLLM's batch-invariance
  requirements on the L4 before `docs/rejected.md` leans on it.

**Next, in order:**

1. A on the busiest at p 0.01 and p 0.003, both with `install false` in one session opened on
   `values-eks-a.yaml` (estimate US$4; the command is in docs/deploy.md section 6, "Driving a
   whole session"). EC2 has been short of on-demand g6.xlarge: four attempts have failed on it,
   the last two on 2026-12-25 evening (runs 51842349638 and 51850599293, both undone clean, no
   replay run). Since then the open waits 50 minutes and the cluster has subnets in five zones,
   not three; neither change has been through a session yet.
   Run 51788337333 is mixed C and A and is never extracted.
2. The break-even curve: the code is in (`ballast/breakeven.py`, README section `breakeven`) and
   fills itself once item 1's two runs are extracted and `ballast report` is run. At p 0.03 C
   costs 2.85 times A per correct answer, so expect "no crossing in the range run".
3. The 03 gate is done for every row there is (`ballast/gate.py`, `results/gate/`): A, B and C
   pass on every window, D is rejected on all three for its failed requests. After item 1's runs
   are extracted, run `tools/gate.sh` again (docs/deploy.md section 6); a test fails until then.
4. The engine table (vLLM, Triton, TensorRT-LLM on one L4) and the scorer table (ONNX Runtime
   on CPU against Triton FIL), per PLAN.md; `docs/engines.md`.
5. `docs/cost.md`, `docs/rejected.md`, the results site, `v0.1.0`.

**Spend:** US$80.14 tagged as of 2026-12-25 19:00 UTC (Cost Explorer lags about a day; the
sessions of 2026-12-25 add roughly US$20). Cap US$140, enforced by `session open`. Check with
Actions, `spend`.

**How a session is run and processed:** `tools/drive_session.sh` under `tools/awake.ps1`
(docs/deploy.md section 6). After it closes: confirm the close log says `"verdict": "clean"`;
`gh run download <replay run> -D runs/<id>`; for open-loop runs, Actions `prices` for the day
and `uv run ballast extract <run dir>... --prices prices/<date>.json`; closed runs need no
prices; then `tools/gate.sh` (new replays only) and `uv run ballast report`,
commit results and README together, push.

**Incidents worth knowing** (each fixed in code):

- Session 5 (2026-12-24): the laptop slept, the lock expired, and the deadline reap crashed
  on `ResourceInUseException` from `delete_cluster`, leaving the cluster up; fixed in `reap()`
  (it carries on to terminate instances) and by the driver refusing replays the lock cannot
  cover. Recovery was a manual watchdog run, then a second close.
- A replay now refuses to start while the server's rollout is unfinished (replay.yml).
- A's second run on the busiest was billed for two idle machines the D replay before it had
  left up (US$0.95, not 0.82); A now pays only for machines that held its server (`cost.serving`).
- The replay wait loop raced a finished container; fixed with `-eq 60`.
- The account ID once showed in Actions logs: role and buckets are secrets now, masked; only
  the variable `AWS_REGION` remains.

## Engineering standard

- Python 3.13. Typed throughout; `mypy --strict` and `ruff` clean in CI. Terraform formatted
  and validated in CI; Helm charts linted.
- Tests that fail meaningfully: thinning keeps the burst shape, the open loop does not slow
  down for a slow server, the mapping is deterministic, the cost of a known session is known,
  a resource left behind fails the teardown check, the cold-start timeline refuses a missing
  event, the gate refuses unpaired outcomes, the scaler thresholds are frozen.
- `pyproject.toml` with pinned major versions and a comment saying why for each pin.
- Docs ship in the same commit as the change.
- Never commit credentials, AWS keys, a Hugging Face token, Terraform state or anything from
  `.env`. AWS is reached from GitHub Actions with a short-lived role, not stored keys.

## Rules specific to this repository

- **No cluster outlives its session.** `ballast session open` writes a lock with an expiry;
  `session close` destroys and then runs `teardown check`, which must find zero billable
  resources tagged `project=ballast`. The hourly watchdog destroys anything tagged and unlocked.
  Never disable either to finish a run.
- **The budget is enforced in code.** `session open` refuses when the project's tagged spend to date plus
  the session's estimate would pass the cap in PLAN.md section 7.
- **No NAT gateway, no load balancer**: both bill by the hour; the replay client runs inside
  the cluster.
- **Never the shared VPS** for anything in this repository; it serves other live demos.
- **The trace supplies arrival times only.** Requests are graded inputs; time is never
  compressed; the thinning factor is printed beside every number.
- **The windows and the scaler thresholds are frozen** before the first measured replay. A
  change is a plan amendment in the same commit.
- **Retries are off** in every measured run, and the client refuses a configuration with them on.
- **A failed or timed-out request is an answer that was not correct**, never dropped.
- **Unplanned spot reclaims during a run are kept and reported**, never filtered out.
- **Nothing timed is reported from the laptop.** k3d and the mock are for development only.
- **Every reported number carries a confidence interval**, every price its date, every latency
  its machine and region.
- **Every model call goes through the portfolio gateway** (`boundary`) as a self-hosted provider.
- **Plain punctuation** in everything written here: no em-dashes or other typographic dashes,
  straight quotes only.

## What goes in the README

The README opens with the one-liner, the results tables and the honest limitation, before any
installation instructions. The report command fills the tables; do not hand-edit them. Record
one approach that was tried and rejected, with the evidence, once the work has produced it.
