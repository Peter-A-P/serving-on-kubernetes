#!/usr/bin/env bash
# Drive one measured session from the laptop through gh (AWS only from Actions):
# open with $OPEN_VALUES, run each "CONF WINDOW VALUES INSTALL P [MODE CONC]" line from $PLAN in order,
# and always close. A line "engines" runs the engine table and the tree scorers instead
# (engines.yml; open with values-eks-coldstart.yaml); "engines ["triton"] false" runs the engines
# listed, and no scorers. A line "wait RUN" waits for a run already started. OPEN_RUN takes over a
# session that an earlier driver opened. Logs to stdout.
set -uo pipefail
cd "$(dirname "$0")/.."
R=$(gh repo view --json nameWithOwner -q .nameWithOwner)
log() { echo "$(date -u +%H:%M:%S) $*"; }
dispatch() { # workflow, args...
  local wf=$1; shift
  local out; out=$(gh workflow run "$wf" -R "$R" "$@" 2>&1)
  local id; id=$(grep -oE 'runs/[0-9]+' <<<"$out" | head -1 | cut -d/ -f2)
  if [ -z "$id" ]; then
    sleep 8
    id=$(gh run list -R "$R" --workflow "$wf" --limit 1 --json databaseId -q '.[0].databaseId')
  fi
  echo "$id"
}
watch() { # run id -> exit status of the run
  local id=$1 st
  while true; do
    st=$(gh run view "$id" -R "$R" --json status,conclusion -q '.status+" "+.conclusion' 2>/dev/null) || { sleep 60; continue; }
    case "$st" in completed*) break ;; esac
    sleep 60
  done
  log "run $id: $st"
  [ "$st" = "completed success" ]
}
close() {
  log "closing"
  local id; id=$(dispatch session.yml -f action=close)
  log "close run $id"
  watch "$id" || log "CLOSE FAILED: run $id"
}
opened=$(date +%s)
id=${OPEN_RUN:-}
[ -n "$id" ] || id=$(dispatch session.yml -f action=open -f estimate_usd="$ESTIMATE" -f purpose="$PURPOSE" -f hours="$HOURS" -f values="$OPEN_VALUES")
log "open run $id"
# A session taken over started when its open did: the lock runs from there.
if [ -n "${OPEN_RUN:-}" ]; then
  opened=$(date -d "$(gh run view "$OPEN_RUN" -R "$R" --json createdAt -q .createdAt)" +%s) || exit 1
fi
if ! watch "$id"; then log "open failed; the open undoes itself"; exit 1; fi
trap close EXIT
while read -r conf window values install p mode conc; do
  [ -z "$conf" ] && continue
  if [ "$conf" = wait ]; then
    log "waiting for run $window"
    watch "$window" || log "run $window FAILED in part: see the run"
    continue
  fi
  # Never start a run the lock cannot cover: a replay is an hour and a quarter with its
  # install, the engines and scorers about two and a half hours, four allowed; engines named
  # on the line, two at a time at most, an hour and a half (25 minutes to start, 45 of levels).
  need=4800; [ "$conf" = engines ] && need=14400
  [ "$conf" = engines ] && [ -n "$window" ] && need=5400
  if [ $(( $(date +%s) - opened + need )) -gt $(( HOURS * 3600 - 1200 )) ]; then
    log "not starting $conf $window p $p: the lock would expire"; continue
  fi
  if [ "$conf" = engines ]; then
    id=$(dispatch engines.yml -f environment=measured ${window:+-f engines="$window"} \
      ${values:+-f scorers="$values"})
    log "engines and scorers: run $id"
    watch "$id" || log "engines FAILED in part: see the run"
    continue
  fi
  id=$(dispatch replay.yml -f configuration="$conf" -f window="$window" -f p="$p" \
    -f environment=measured -f values="$values" -f install="$install" \
    -f mode="${mode:-open}" -f concurrency="${conc:-1}")
  log "replay $conf $window ($values, install $install, p $p, ${mode:-open} c${conc:-1}): run $id"
  watch "$id" || log "replay $conf $window FAILED"
done <<< "$PLAN"
