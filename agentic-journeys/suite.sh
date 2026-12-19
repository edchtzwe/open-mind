#!/usr/bin/env bash
# suite.sh — run every journey against one fresh throwaway store.
#
# Mechanical failures only: a tool error, a dead worker, a timeout or a
# non-zero journey fails the suite. Relevance and answer quality are the
# judging agent's call, recorded separately — never asserted here.
# Never in CI: needs a live server, a live worker and a real embedding model.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RUNS="$HERE/runs"

# Snapshot existing runs so we can tell the new one apart — runs/ keeps old
# timestamps on disk, and the newest old run also has a port file.
BEFORE="$(ls -1 "$RUNS" 2>/dev/null | sort || true)"

echo "starting throwaway store + server..."
"$HERE/serve.sh" > "$RUNS/../serve.out" 2>&1 &
SERVE_PID=$!
cleanup() {
  pkill -P "$SERVE_PID" 2>/dev/null || true
  kill "$SERVE_PID" 2>/dev/null || true
}
trap cleanup EXIT

RUN=""
for _ in $(seq 1 60); do
  NEW="$(ls -1 "$RUNS" 2>/dev/null | sort | comm -13 <(printf '%s\n' "$BEFORE") - || true)"
  if [ -n "$NEW" ]; then
    CANDIDATE="$RUNS/$(printf '%s\n' "$NEW" | tail -1)"
    [ -f "$CANDIDATE/port" ] && { RUN="$CANDIDATE"; break; }
  fi
  sleep 1
done
[ -n "$RUN" ] && [ -f "$RUN/port" ] || { echo "serve.sh never produced a run dir" >&2; exit 1; }

PORT="$(cat "$RUN/port")"
for _ in $(seq 1 60); do
  curl -s -o /dev/null "http://127.0.0.1:$PORT/mcp" && break
  sleep 1
done

if [ "$#" -gt 0 ]; then
  JOURNEYS=("$@")
else
  JOURNEYS=(
    01_orient
    02_record_retrieve
    03_exact_lookup
    04_absent_fact
    05_adversarial
    06_take_it_out
    07_keep_digging
    08_solid_stuff
    09_know_your_role
    10_delete_it
    11_restore
    12_rename
  )
fi

declare -a RESULTS
FAILED=0
for journey in "${JOURNEYS[@]}"; do
  echo "=== $journey"
  EXPECTED_FILE="$RUN/expected_refusals.log"
  BEFORE_EXPECTED=0
  [ -f "$EXPECTED_FILE" ] && BEFORE_EXPECTED="$(wc -l < "$EXPECTED_FILE")"
  BEFORE_SERVER="$(wc -l < "$RUN/server.log")"
  if bash "$HERE/$journey.sh" 2>&1 | tee -a "$RUN/$journey.log"; then
    if grep -q '"isError":true' "$RUN/$journey.log"; then
      RESULTS+=("{\"journey\":\"$journey\",\"mechanical\":\"tool-error\"}")
      FAILED=1
    elif ! python3 - "$RUN" "$BEFORE_EXPECTED" "$BEFORE_SERVER" <<'PY'
import collections, json, pathlib, sys

run = pathlib.Path(sys.argv[1])
before_expected = int(sys.argv[2].strip() or 0)
before_server = int(sys.argv[3].strip() or 0)

expected_path = run / "expected_refusals.log"
expected = []
if expected_path.exists():
    expected = [
        line.strip()
        for line in expected_path.read_text().splitlines()[before_expected:]
        if line.strip()
    ]
server_lines = (run / "server.log").read_text().splitlines()[before_server:]
events = collections.Counter()
for line in server_lines:
    if '"event":"' not in line:
        continue
    try:
        payload = json.loads(line)
    except ValueError:
        continue
    event = payload.get("event", "")
    if event.endswith(".rejected"):
        events[event] += 1

want = collections.Counter(expected)
missing = {event: (count, events.get(event, 0)) for event, count in want.items() if events.get(event, 0) < count}
unexpected = {event: count for event, count in events.items() if event not in want}
if missing or unexpected:
    if missing:
        print(f"telemetry: missing expected rejection events: {missing}", file=sys.stderr)
    if unexpected:
        print(f"telemetry: unexpected rejection events in server.log: {unexpected}", file=sys.stderr)
    sys.exit(1)
PY
    then
      RESULTS+=("{\"journey\":\"$journey\",\"mechanical\":\"telemetry-missing\"}")
      FAILED=1
    else
      RESULTS+=("{\"journey\":\"$journey\",\"mechanical\":\"pass\"}")
    fi
  else
    RESULTS+=("{\"journey\":\"$journey\",\"mechanical\":\"fail\"}")
    FAILED=1
  fi
done

RUN_DIR="$RUN" RESULTS_JSON="[$(IFS=,; echo "${RESULTS[*]}")]" FAILED="$FAILED" \
  python3 - <<'PY'
import json, os, pathlib
run = pathlib.Path(os.environ["RUN_DIR"])
(run / "run.json").write_text(json.dumps({
    "branch": os.popen("git -C " + str(run.parents[1]) + " branch --show-current").read().strip(),
    "run_dir": str(run),
    "journeys": json.loads(os.environ["RESULTS_JSON"]),
    "mechanical": "fail" if os.environ["FAILED"] == "1" else "pass",
}, indent=2) + "\n")
print("wrote", run / "run.json")
PY

exit "$FAILED"
