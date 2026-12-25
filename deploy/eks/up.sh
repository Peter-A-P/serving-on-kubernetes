#!/usr/bin/env bash
# Everything inside a session's cluster, after `terraform apply` in deploy/terraform/session:
# Karpenter and its node pools, Prometheus, KEDA, and the chart. Run by
# .github/workflows/session.yml; deploy/eks/down.sh undoes it before `terraform destroy`.
#
#   VALUES=values-eks-mock.yaml IMAGE=<ecr>/ballast/cpu:<tag> deploy/eks/up.sh
#
# IMAGE is the CPU image (the replay client, and the mock server); SERVER_IMAGE, if set, is the
# server's own (vLLM's, mirrored into ECR).
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
TF="$ROOT/deploy/terraform/session"
NS=${NS:-ballast}
VALUES=${VALUES:?set VALUES to a values file in deploy/helm/ballast}
IMAGE=${IMAGE:?set IMAGE to the CPU image}
SERVER_IMAGE=${SERVER_IMAGE:-$IMAGE}
# shellcheck source=SCRIPTDIR/../versions.env
source "$ROOT/deploy/versions.env"

CLUSTER=$(terraform -chdir="$TF" output -raw cluster_name)
REGION=$(terraform -chdir="$TF" output -raw region)
QUEUE=$(terraform -chdir="$TF" output -raw karpenter_queue)
NODE_ROLE=$(terraform -chdir="$TF" output -raw karpenter_node_role)
SYSTEM='ballast\.dev/pool=system'

aws eks update-kubeconfig --name "$CLUSTER" --region "$REGION" >/dev/null

# Karpenter on the system node group: it cannot run on nodes it provisions.
helm upgrade --install karpenter oci://public.ecr.aws/karpenter/karpenter \
  --version "$KARPENTER_CHART" --namespace kube-system \
  --set settings.clusterName="$CLUSTER" \
  --set settings.interruptionQueue="$QUEUE" \
  --set replicas=1 \
  --set nodeSelector."$SYSTEM" \
  --set controller.resources.requests.cpu=250m \
  --set controller.resources.requests.memory=512Mi \
  --wait

# shellcheck disable=SC2016 # the single quotes name envsubst's variables on purpose
CLUSTER="$CLUSTER" NODE_ROLE="$NODE_ROLE" envsubst '${CLUSTER} ${NODE_ROLE}' \
  < "$ROOT/deploy/eks/nodepools.yaml" | kubectl apply -f -

helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
helm repo add kedacore https://kedacore.github.io/charts >/dev/null
helm repo add nvdp https://nvidia.github.io/k8s-device-plugin >/dev/null
helm repo update >/dev/null

# The NVIDIA device plugin, so a GPU node advertises nvidia.com/gpu and the vLLM pod can ask
# for it. The EKS AL2023 NVIDIA image has the driver but not the plugin. A DaemonSet on the
# serve-gpu pool's nodes only (its chart's default affinity, matched by nodepools.yaml's label,
# and its default toleration of the GPU taint); on a CPU session it runs nowhere.
helm upgrade --install nvidia-device-plugin nvdp/nvidia-device-plugin \
  --version "$DEVICE_PLUGIN_CHART" --namespace kube-system --wait

# The same Prometheus as on k3d (deploy/k3d/up.sh), pinned to the system node.
helm upgrade --install prometheus prometheus-community/prometheus \
  --version "$PROMETHEUS_CHART" --namespace monitoring --create-namespace \
  --set alertmanager.enabled=false \
  --set prometheus-pushgateway.enabled=false \
  --set prometheus-node-exporter.enabled=false \
  --set kube-state-metrics.enabled=false \
  --set server.persistentVolume.enabled=false \
  --set server.global.scrape_interval=5s \
  --set server.global.scrape_timeout=4s \
  --set server.nodeSelector."$SYSTEM" \
  --wait

helm upgrade --install keda kedacore/keda \
  --version "$KEDA_CHART" --namespace keda --create-namespace \
  --set nodeSelector."$SYSTEM" \
  --wait

# The KEDA HTTP add-on, for configuration D's wake from zero (PLAN.md 2.6, amended
# 2026-11-22). One replica of each part: the replay is the only client.
helm upgrade --install http-add-on kedacore/keda-add-ons-http \
  --version "$HTTP_ADDON_CHART" --namespace keda \
  --set scaler.replicas=1 --set interceptor.replicas.min=1 --set interceptor.replicas.max=1 \
  --set operator.nodeSelector."$SYSTEM" --set scaler.nodeSelector."$SYSTEM" \
  --set interceptor.nodeSelector."$SYSTEM" \
  --wait

# What the cluster looked like when the server did not come up, printed before the failed
# open's undo destroys it: the only record of why (the first GPU session left none).
diagnose() {
  echo "::group::why the server is not ready"
  kubectl get nodeclaims,nodes -o wide || true
  kubectl -n "$NS" get pods -o wide || true
  kubectl -n "$NS" describe pods -l app.kubernetes.io/name=ballast-server | tail -60 || true
  kubectl -n "$NS" logs -l app.kubernetes.io/name=ballast-server --tail=80 --all-containers || true
  kubectl -n kube-system get pods -l app.kubernetes.io/name=nvidia-device-plugin -o wide || true
  kubectl get events -A --sort-by=.lastTimestamp | tail -40 || true
  echo "::endgroup::"
}

# 50 minutes: on 2026-12-25 EC2 refused an on-demand g6.xlarge for 26 minutes in every zone, and
# the node it then sold was still pulling the 8.7 GB image when a 30-minute wait ran out.
if ! helm upgrade --install ballast "$ROOT/deploy/helm/ballast" \
  --namespace "$NS" --create-namespace \
  -f "$ROOT/deploy/helm/ballast/$VALUES" \
  --set server.image="$SERVER_IMAGE" --set replay.image="$IMAGE" \
  --wait --timeout 50m; then
  diagnose
  exit 1
fi

kubectl -n "$NS" get deploy,svc,scaledobject
kubectl get nodepools,nodeclaims,nodes -o wide
