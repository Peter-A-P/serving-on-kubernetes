# What an hour cost, and how it is counted

The arithmetic behind every US$ in the README (`ballast/cost.py`, PLAN.md 2.4), and what it
says about where a cluster's money goes.

## How it is counted

- **From machines that were up, not from utilisation.** `deploy/eks/ledger.sh` writes every node
  and server pod every 15 seconds. A machine costs its seconds inside the replayed hour.
- **At prices read from AWS** on the day the prices file is dated (`prices/<date>.json`): the
  on-demand list price, and the spot price of the machine's own zone at the time. A machine
  with no price stops the computation.
- **A pays for one machine**: the g6.xlarge, its disk and its public address. A machine left on
  needs no control plane and no system nodes.
- **B, C and D pay for a cluster**: every GPU machine, two t3.large system nodes, every disk and
  address, and the EKS control plane.
- **Per correct answer** divides the hour by the answers with every field right. A failed
  request is not correct.

Left out: tax, the ECR and S3 storage and the snapshots kept between sessions, data transfer,
the load client's share of a system node (it is not taken off, which counts slightly against B,
C and D), and anyone's time.

## Where the money went

The busiest hour, in US$, from `results/replays/`:

| Configuration | p | GPU machines | System nodes | EKS | Disks and addresses | The hour |
|---|---|---:|---:|---:|---:|---:|
| A (run of 2026-12-21) | 0.03 | 0.80 | 0 | 0 | 0.02 | 0.82 |
| B | 0.03 | 2.34 | 0.17 | 0.10 | 0.06 | 2.67 |
| C (first run) | 0.03 | 2.10 | 0.17 | 0.10 | 0.06 | 2.43 |
| C (second run) | 0.03 | 1.93 | 0.17 | 0.10 | 0.06 | 2.25 |
| D | 0.03 | 1.80 | 0.17 | 0.10 | 0.05 | 2.12 |
| C | 0.01 | 1.30 | 0.17 | 0.10 | 0.04 | 1.61 |
| C | 0.003 | 0.67 | 0.17 | 0.10 | 0.03 | 0.97 |
| A | 0.003 | 0.80 | 0 | 0 | 0.02 | 0.82 |

**The cluster costs US$0.27 an hour before it serves anything.** That is the control plane and
the two system nodes. At p 0.003 C ran one spot machine for the whole hour, so the two
configurations had the same single GPU: spot saved US$0.13 on it and the cluster's fixed part
cost twice that.

**At the busiest level the difference is GPU hours.** C used 2.76 and 2.55 of them against A's
one. The fixed part would be shared if the cluster ran other services; the GPU hours would not.

**Scaling to zero saved almost nothing in the quiet hour**: D cost US$1.19 and C US$1.22. The
404 requests in it were spread widely enough that D ran 1.19 GPU hours, and it failed 62 of
them while its first machine started.

## What the project spent

The project's own spend is a different number from an hour's cost: it includes failed opens,
image pulls, storage and the runs that were not reported. It is read from Cost Explorer by tag
(Actions, `spend`), which lags about a day: US$94.49 on 2026-12-29, before tax,
against a cap of US$140 that `ballast session open` enforces. The estimate it is read against
is in PLAN.md section 7.
