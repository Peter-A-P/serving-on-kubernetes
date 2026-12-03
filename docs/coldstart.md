# Cold start

How long a new replica takes, from being asked for to its first token, and where the time
goes (PLAN.md 2.8). Nothing here is a result yet; the table below is filled by
`ballast coldstart table` from the measured runs.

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
Fast Snapshot Restore would remove that but bills by the hour per snapshot and zone, so it is
not used; the lazy reads land in the snapshot and baked arms' load interval, where they happen.

## The bake

`deploy/eks/bake.sh`, run by the `coldstart` workflow inside a session, once per input (base
image, revision, images): a plain m6i.large, never a cluster node, boots the EKS AL2023 NVIDIA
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
5. Record the pod, its events, its node and NodeClaim, the init and server logs and the probe.

A start that never becomes ready is recorded with its reason and counted, never dropped.

## The intervals (`ballast/coldstart/timeline.py`)

| Interval | From | To |
|---|---|---|
| node | the pod's creation | the pod scheduled: a node ready, joined and advertising its GPU |
| image | the kubelet's pull of the vLLM image (zero, and said so, when it is already there) | |
| weights | the init container's image pull and run | |
| load | the server container's start | the pod ready |
| first token | the probe sent | its first token |

`total` is the pod's creation to ready plus the first token: what a request waiting for this
replica would have seen. `other` is what the five do not cover. A record missing any event is
refused, never read as zero (`tests/test_timeline.py`). Every number is a median with a 95%
bootstrap interval over the starts, with the node's capacity type (spot or on demand) beside it.
