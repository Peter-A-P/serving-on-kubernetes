#!/usr/bin/env bash
# Delete the development cluster. Nothing on the laptop bills, but it holds memory.
set -euo pipefail
k3d cluster delete "${CLUSTER:-ballast-dev}"
