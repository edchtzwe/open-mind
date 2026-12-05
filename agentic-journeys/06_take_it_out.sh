#!/usr/bin/env bash
# 06_take_it_out.sh — get a wiki out as pages someone could drop into a vault.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Self-seed the wiki to export.
"$HERE/create_wiki.sh" journeys-export
"$HERE/write_document.sh" \
  wiki=journeys-export \
  title='Harbour Crane Maintenance' \
  sections:='[{"position":1,"heading":"Daily check","body":"The harbour crane needs its lubrication topped up every Tuesday before the first lift."}]' \
  log_entry='Recorded the harbour crane maintenance routine.' \
  progress:='{"slug":"harbour-crane","sections":[{"position":1,"heading":"What changed","body":"Added the harbour crane note."}]}'

# The export runs in the background: queue it, then poll until it finishes.
STATUS="$("$HERE/export_wiki.sh" journeys-export)"
echo "$STATUS"
JOB="$(printf '%s' "$STATUS" | sed -n 's/^data: //p' | python3 -c '
import json, sys
data = json.load(sys.stdin)
for block in (data.get("result") or {}).get("content") or []:
    if block.get("type") == "text":
        print(json.loads(block["text"]).get("job_id", ""))
        break
')"
[ -n "$JOB" ] || { echo "could not read job_id out of the export response" >&2; exit 1; }

RESULT=""
for _ in $(seq 1 60); do
  RESULT="$("$HERE/export_wiki_status.sh" "$JOB")"
  echo "$RESULT"
  printf '%s' "$RESULT" | grep -q '"done"\|"failed"' && break
  sleep 1
done

printf '%s' "$RESULT" | grep -q '"done"' || { echo "export did not finish: $RESULT" >&2; exit 1; }
printf '%s' "$RESULT"
