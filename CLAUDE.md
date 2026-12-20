# Working notes for Claude Code

This repository is Same Answers, a Tenth of the Servers (working title), package `ballast`:
replaying a public production LLM traffic trace against small published fine-tunes on a
Kubernetes cluster that scales itself and on one machine left on, and measuring cost per
correct answer, user latency, cold start, recovery from a spot reclaim, and whether answers
change under load. The plan is in [PLAN.md](PLAN.md); the diagrams in
[docs/architecture.md](docs/architecture.md). Status (2026-12-20): built; cold start, reclaim and configuration A measured, B, C and D next.

## Read first

- [README.md](README.md): what this is and, once there are any, the result tables.
- [PLAN.md](PLAN.md): the design. Do not deviate from it silently; if something in it turns
  out wrong, change the plan in the same commit as the code and say why in the commit message.
- `docs/data.md`, `docs/deploy.md`, `docs/coldstart.md`, `docs/reclaim.md`, `docs/engines.md`
  and `docs/cost.md` once they exist.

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
