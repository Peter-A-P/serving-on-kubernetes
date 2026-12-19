#!/usr/bin/env bash
# The node ledger of a replay (.github/workflows/replay.yml): every node (type, spot or on
# demand, zone, when it came) and every server pod (its node, whether it is ready), one JSON
# line every 15 s, appended to $1 until killed. Nodes Karpenter removes during the run are in
# it until they go; the cost of the window is read from it (PLAN.md 2.4, ballast cost).
set -uo pipefail
out=$1
# shellcheck disable=SC2016 # jq's variables, not the shell's
filter='{
  t: $t,
  nodes: [$n.items[] | {
    name: .metadata.name,
    created: .metadata.creationTimestamp,
    type: .metadata.labels["node.kubernetes.io/instance-type"],
    capacity: (.metadata.labels["karpenter.sh/capacity-type"]
               // .metadata.labels["eks.amazonaws.com/capacityType"]),
    zone: .metadata.labels["topology.kubernetes.io/zone"],
    pool: .metadata.labels["ballast.dev/pool"],
    provider: .spec.providerID
  }],
  pods: [$p.items[] | {
    name: .metadata.name,
    node: .spec.nodeName,
    ready: ([.status.conditions[]? | select(.type == "Ready") | .status][0] == "True")
  }]
}'
while true; do
  t=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  if nodes=$(kubectl get nodes -o json 2>/dev/null); then
    pods=$(kubectl -n ballast get pods -l app.kubernetes.io/name=ballast-server -o json 2>/dev/null \
      || echo '{"items": []}')
    jq -cn --arg t "$t" --argjson n "$nodes" --argjson p "$pods" "$filter" >> "$out"
  fi
  sleep 15
done
