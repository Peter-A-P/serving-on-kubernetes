#!/usr/bin/env bash
# One engine's runs of the engine table (PLAN.md 2.12): the replay Job once per level, one after
# another, against the engine's own release. The levels and their order are ballast/engines.py's.
# Stops at the first Job that fails; the prompt check fails one before its clock starts.
#
#   ENGINE=triton CPU_IMAGE=<image> UPLOAD=s3://<bucket>/runs RUN_KEY=<id> \
#     ENVIRONMENT=development LEVELS="64 4 2 8 1" bash deploy/eks/engine-levels.sh
set -euo pipefail
: "${ENGINE:?}" "${CPU_IMAGE:?}" "${UPLOAD:?}" "${RUN_KEY:?}" "${ENVIRONMENT:?}" "${LEVELS:?}"
release="eng-$ENGINE"
for c in $LEVELS; do
  run="engine-$ENGINE-c$c-$RUN_KEY"
  helm template "$release" deploy/helm/ballast -n ballast \
    -f deploy/helm/ballast/values-eks-coldstart.yaml --show-only templates/replay-job.yaml \
    --set server.image=unused --set replay.image="$CPU_IMAGE" \
    --set replay.enabled=true --set replay.runName="$run" --set replay.mode=closed \
    --set replay.concurrency="$c" --set replay.engine="$ENGINE" \
    --set replay.environment="$ENVIRONMENT" --set replay.upload="$UPLOAD" |
    kubectl -n ballast apply -f -
  state=running
  for _ in $(seq 360); do # an hour; the longest level is about twenty minutes
    case "$(kubectl -n ballast get job "replay-$run" -o jsonpath='{.status.succeeded}/{.status.failed}')" in
      1/*) state=finished; break ;;
      */1) state=failed; break ;;
    esac
    sleep 10
  done
  kubectl -n ballast logs "job/replay-$run" --tail 30 || true
  if [ "$state" != finished ]; then
    echo "$run: $state" >&2
    kubectl -n ballast logs "deploy/$release-server" --tail 60 >&2 || true
    exit 1
  fi
done
