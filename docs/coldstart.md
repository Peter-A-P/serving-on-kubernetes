# Cold start

How long a new replica takes, from being asked for to its first token, and where the time
goes (PLAN.md 2.8). The result is the README's cold-start table, ten starts per arm.

## Where the numbers come from

Each start's bundle (pod, events, node, NodeClaim, logs, probe) is in the results bucket under
`coldstart/<run id>/<arm>/` and in the run's artifacts. Bundles name the account's registry
and buckets, so they are not committed; `ballast coldstart extract <dirs>` reduces them to
`results/coldstart.jsonl`, one line per start with its intervals, which is. `ballast report`
renders the README's table from that file, and `tests/test_report.py` fails if the README
differs from what it renders.

The forty starts are from the `coldstart` runs 47084652341 (hub, five), 47231111902 (hub and
s3, five and four; snapshot and baked, four each), 47253332319 (snapshot and baked, three
each) and 47322848109 (s3, six; snapshot and baked, three each), 2026-12-03 and 2026-12-04.
The first run's snapshot, baked and s3 starts are left out: the disk arms ran the rejected
configuration below, and s3's bundles did not reach the artifacts. Seven baked starts ran on
the bake of 2026-12-04 00:00 and three on the bake of 11:20, made again because the bake key
stopped including the CPU image (deploy/eks/bake.sh): the same weights and server image.

## The four arms

Each arm differs only in where the weights come from. The server pod has an init container,
`weights`, on the CPU image (`ballast coldstart fetch`), which puts the pinned revision of 06's
2B (about 10.2 GB, one safetensors file) in `/weights`; vLLM then loads that directory with
06's command line, under the same served name.

| Arm | Where the weights come from | What is already on the node |
|---|---|---|
| hub | The Hugging Face hub, with `snapshot_download`: the call vLLM makes itself when given a repository name, with its parallel Xet transfer | nothing |
| s3 | The kept weight bucket in the same region, boto3 with 16 parallel ranged downloads | nothing |
| snapshot | A second EBS volume restored from a snapshot of the weights, mounted read-only by the node's user data | the weights, lazily |
| baked | A machine image: the same EKS AL2023 NVIDIA image Karpenter uses, with the weight volume and the server, weights and device-plugin images already in containerd | the weights, lazily, and the images |

The hub arm fetches in the init container rather than inside vLLM, so the arms have the same
shape and the weight time is timed the same way in all four; it is the same library and the
same files vLLM would fetch.

A volume restored from a snapshot reads its blocks from S3 the first time they are touched.
The disk arms' init container reads every byte of the weights once, 32 reads of 16 MiB in
flight, before vLLM starts: the volume's fetch is timed as the weights, and the file is left
in the page cache, as the hub and s3 arms' download leaves theirs. The node classes ask EBS
to initialise each restored volume at 300 MiB/s (the provisioned rate for volume
initialisation, about US$0.0036 per GiB of snapshot data in us-east-1, checked 2026-12-03),
so the fetch runs at a known rate instead of whatever the lazy reads get. Fast Snapshot
Restore would do the same but bills by the hour per snapshot and zone, so it is not used.

## Tried and rejected: letting vLLM read the restored volume itself

The first session (2026-12-03, run 47084652341) mounted the volume and let vLLM read the
weights from it directly, at no initialisation rate. vLLM reads the 10.2 GB file one piece at
a time, and each first read of a block waits for S3:

| Arm | Starts | Loading weights took (vLLM's log) | load | total |
|---|---|---|---|---|
| hub (downloaded into the pod) | 5 | 77 s | 298 s | 723 s |
| snapshot | 2 | 1061 and 1098 s | 1289 s | 2005 s |
| baked | 1 ready, 1 not ready after 2700 s | 1243 s | 2052 s | 2233 s |

About 9 MB/s: a cache that made the start three times slower than no cache at all. The baked
arm's server image was "already present on machine" (image 0 s against 255 s for the hub
arm), so the image half of the bake worked; its root volume is restored from a snapshot too,
which is why its engine start (270 s against 125 s) was slower again. These starts are kept
in the results bucket under coldstart/47084652341/ and are not part of the table.

## The bake

`deploy/eks/bake.sh`, run by the `coldstart` workflow inside a session, once per input (base
image, revision, the vLLM and device-plugin images; not the CPU image, which is rebuilt on
every commit and is pulled over the baked layers at start, inside the weights interval): a plain m6i.large, never a cluster node, boots the EKS AL2023 NVIDIA
image Karpenter would give a GPU node, downloads the weights from the hub and checks them
against the hub's SHA-256, copies them to the weight bucket and onto a 20 GiB volume, pulls the
three images into containerd's Kubernetes namespace, and powers off. The volume is
snapshotted (the snapshot arm), the instance imaged (the baked arm) and terminated. Older bakes
are deleted. The snapshot and the image are kept resources, listed by every teardown check.

## One start

`ballast coldstart run`, from the workflow, one start after another on an arm's own node pool
(one g6.xlarge at most):

1. Scale to zero, delete the pool's NodeClaims, wait until no pod and no node is left.
2. Scale to one. The pod's creation is the moment the replica was asked for.
3. Wait for the pod to be ready (vLLM's /health, probed every 2 s).
4. Send the first of 06's test filings, with 06's zero-shot prompt, from inside the server
   container, timed with the node's clock.
5. Record the pod, its events, its node and NodeClaim, Karpenter's events on every NodeClaim
   the pool made during the start (the failed launches), the init and server logs and the probe.

A start that never becomes ready is recorded with its reason and counted, never dropped.

Before its first round each arm runs a preflight that fails in a minute or two if the arm
cannot work: the pool `cs-<arm>` missing (the session was opened with other values), its node
class not ready, a snapshot it maps missing or incomplete, the deployment missing, or no
weights where the s3 arm reads them. It reads the cluster and AWS only. The arm's job limit
follows its rounds: 140 minutes for one, 255 for two, 355 for three (each round keeps its own
115). The long failed runs of 2026-12-03 and 04 were slow starts that worked, which no
preflight can tell from good ones; the parallel pre-read is what fixed them.

## The intervals (`ballast/coldstart/timeline.py`)

| Interval | From | To |
|---|---|---|
| node | the pod's creation | the pod scheduled: a node ready, joined and advertising its GPU |
| of which capacity | the pod's creation | the NodeClaim that launched was created: Karpenter's failed launches before it |
| of which launch | that NodeClaim | the pod scheduled: boot, join, the device plugin |
| image | the kubelet's pull of the vLLM image (zero, and said so, when it is already there) | |
| weights | the init container's image pull and run | |
| load | the server container's start | the pod ready |
| first token | the probe sent | its first token |

`total` is the pod's creation to ready plus the first token: what a request waiting for this
replica would have seen. `other` is what the five do not cover. A record missing any event is
refused, never read as zero (`tests/test_timeline.py`). Every number is a median with a 95%
bootstrap interval over the starts, with the node's capacity type (spot or on demand) beside it.

The capacity wait is EC2's, not the arm's: in the second session (2026-12-04) Karpenter's
launches of g6.xlarge in us-east-1 failed for up to 36 minutes before one held, retried about
every three minutes, and the snapshot and baked arms got their nodes in the same second; the
NodeClaim events name it, `InsufficientInstanceCapacity`. It is
reported apart so the caches are compared on launch onward, and kept in the total, because a
scaler asking for a replica in us-east-1 that night would have waited for it too.
