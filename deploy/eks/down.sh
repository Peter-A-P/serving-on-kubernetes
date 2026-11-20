#!/usr/bin/env bash
# Undo deploy/eks/up.sh before `terraform destroy`, in the order that leaves nothing behind.
#
# Karpenter's nodes are not in Terraform's state. If the cluster were destroyed with them
# still running, their controller would be gone and nothing would terminate them, so: remove
# the chart (no pods left to hold a node), delete the node pools (Karpenter drains and
# terminates every node it launched), wait until no NodeClaim is left, then uninstall
# Karpenter. The teardown check after `terraform destroy` catches anything this misses, and
# the watchdog reaps it.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
TF="$ROOT/deploy/terraform/session"
NS=${NS:-ballast}
WAIT_S=${WAIT_S:-600}

CLUSTER=$(terraform -chdir="$TF" output -raw cluster_name 2>/dev/null || true)
REGION=$(terraform -chdir="$TF" output -raw region 2>/dev/null || true)
if [ -z "$CLUSTER" ]; then
  echo "no session cluster in state; nothing to undo"
  exit 0
fi
if ! aws eks update-kubeconfig --name "$CLUSTER" --region "$REGION" >/dev/null 2>&1; then
  echo "cluster $CLUSTER does not answer; leaving the rest to terraform destroy and the check"
  exit 0
fi

helm uninstall ballast --namespace "$NS" --wait 2>/dev/null || true
kubectl delete nodepools --all --wait=false 2>/dev/null || true

deadline=$(( $(date +%s) + WAIT_S ))
while :; do
  left=$(kubectl get nodeclaims --no-headers 2>/dev/null | wc -l | tr -d ' ')
  [ "$left" = "0" ] && break
  if [ "$(date +%s)" -ge "$deadline" ]; then
    echo "WARNING: $left NodeClaims still present after ${WAIT_S}s; the teardown check will list them" >&2
    break
  fi
  sleep 10
done

kubectl delete ec2nodeclasses --all --wait=true --timeout=120s 2>/dev/null || true
helm uninstall karpenter --namespace kube-system --wait 2>/dev/null || true
echo "cluster $CLUSTER emptied; ready for terraform destroy"
