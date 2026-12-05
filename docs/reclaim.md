# The spot reclaim

What a cheap spot node costs when AWS takes it away, and whether an interruption handler or a
warm spare is worth having (PLAN.md 2.9). Nothing here is a result yet.

## The four arms

Every run replays configuration C (`deploy/helm/ballast/values-eks-c.yaml`: the scaler on,
one to three replicas on the serve-gpu pool, spot first) and has one of its spot GPU nodes
reclaimed at a fixed point in the hour.

| Arm | Interruption handler | Warm spare |
|---|---|---|
| none | off | none |
| handler | on | none |
| spare | off | one |
| both | on | one |

**The handler** is Karpenter's own: it reads the spot interruption warnings from the session's
SQS queue (`deploy/terraform/session`, `settings.interruptionQueue`), cordons and drains the
node on the two-minute notice and asks for a replacement at once. Off, Karpenter is installed
without the queue and learns that the node is gone only when the instance is.

**The warm spare** is one more ready vLLM replica outside the scaler (`spare.enabled` in the
chart): a second deployment, `<release>-server-spare`, pinned to an on-demand node so the
reclaim cannot take it, behind the same Service, so it takes its share of the traffic all the
time and all of it when the scaled replicas are gone. The scaler's query leaves it out
(`ballast_dev_role!="spare"`, the pod label as Prometheus maps it), so the scaled replicas are
counted as they would be without it; the spare's load is simply not theirs.
