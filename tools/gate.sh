#!/usr/bin/env bash
# Decide every headline row against the unloaded reference with the 03 gate (ballast/gate.py)
# and write results/gate/ledger.jsonl afresh. $1 is a checkout of ai-release-gate at v0.1.0
# after `uv sync --frozen --extra gate`; its environment is its own, because its gateway pin
# is not this project's. Four rows at a time: each loads scipy and polars, and fourteen at once
# ran a laptop out of memory.
set -euo pipefail
gate=$(cd "$1" && pwd)
here=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$here"
uv run ballast gate-export --out "$work"

decide() { # the gate exits 1 on a block, so success is a record in the row's own ledger
  local row
  row=$(basename "$1" .json)
  (cd "$gate" && uv run --no-sync gate compare --spec "$work/spec.yaml" \
    --baseline "$work/reference.json" --candidate "$1" --ledger "$work/$row.jsonl") \
    > "$work/$row.txt" 2>&1 || true
  if [ ! -s "$work/$row.jsonl" ]; then
    tail -n 5 "$work/$row.txt" >&2
    echo "$row: the gate wrote no decision" >&2
    return 1
  fi
  echo "$row: $(head -n 1 "$work/$row.txt")"
}
export -f decide
export gate work
# shellcheck disable=SC2016 # expanded by the inner shell, not this one
printf '%s\0' "$work"/*-p*.json | xargs -0 -n 1 -P 4 bash -c 'decide "$1"' _
mkdir -p results/gate
cat "$work"/*-p*.jsonl > results/gate/ledger.jsonl
cp "$work/spec.yaml" results/gate/spec.yaml
