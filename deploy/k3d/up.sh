#!/usr/bin/env bash
# A development cluster on the laptop: k3d, Prometheus, KEDA, the chart against the CPU mock.
# Free, and never timed (CLAUDE.md). Tear it down with deploy/k3d/down.sh.
set -euo pipefail

CLUSTER=${CLUSTER:-ballast-dev}
NS=${NS:-ballast}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
# shellcheck source=SCRIPTDIR/../versions.env
source "$ROOT/deploy/versions.env"

if ! k3d cluster list "$CLUSTER" >/dev/null 2>&1; then
  k3d cluster create "$CLUSTER" --agents 1 --wait
fi
kubectl config use-context "k3d-$CLUSTER" >/dev/null

docker build -q -t ballast-cpu:dev -f "$ROOT/deploy/images/cpu.Dockerfile" "$ROOT"
k3d image import ballast-cpu:dev -c "$CLUSTER"

helm repo add prometheus-community https://prometheus-community.github.io/helm-charts >/dev/null
helm repo add kedacore https://kedacore.github.io/charts >/dev/null
helm repo update >/dev/null

# Prometheus with only the server: no alertmanager, pushgateway or node exporter, and a
# 5-second scrape so the scaler sees the queue the mock reports without a long lag.
helm upgrade --install prometheus prometheus-community/prometheus \
  --version "$PROMETHEUS_CHART" --namespace monitoring --create-namespace \
  --set alertmanager.enabled=false \
  --set prometheus-pushgateway.enabled=false \
  --set prometheus-node-exporter.enabled=false \
  --set kube-state-metrics.enabled=false \
  --set server.persistentVolume.enabled=false \
  --set server.global.scrape_interval=5s \
  --set server.global.scrape_timeout=4s \
  --wait

helm upgrade --install keda kedacore/keda \
  --version "$KEDA_CHART" --namespace keda --create-namespace --wait

# The KEDA HTTP add-on, for configuration D's wake from zero (PLAN.md 2.6, amended
# 2026-11-22). One replica of each part: the replay is the only client.
helm upgrade --install http-add-on kedacore/keda-add-ons-http \
  --version "$HTTP_ADDON_CHART" --namespace keda \
  --set scaler.replicas=1 --set interceptor.replicas.min=1 --set interceptor.replicas.max=1 \
  --wait

helm upgrade --install ballast "$ROOT/deploy/helm/ballast" \
  --namespace "$NS" --create-namespace \
  -f "$ROOT/deploy/helm/ballast/values-k3d.yaml" --wait

kubectl -n "$NS" get deploy,svc,scaledobject
