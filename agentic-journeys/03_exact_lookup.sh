#!/usr/bin/env bash
# 03_exact_lookup.sh — retrieve a document by identifier, not by where it lives.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Own wiki: every journey self-seeds so it runs standalone, and a distinct
# name per journey keeps suite runs from tripping over a duplicate create.
"$HERE/create_wiki.sh" journeys-lookup
WRITE="$("$HERE/write_document.sh" \
  wiki=journeys-lookup \
  title='Anchorage Survey Notes' \
  sections:='[{"position":1,"heading":"Findings","body":"The eastern anchorage sits four metres deeper than the 2019 survey recorded."}]' \
  log_entry='Recorded the anchorage survey findings.' \
  progress:='{"slug":"anchorage-survey","sections":[{"position":1,"heading":"What changed","body":"Added the anchorage survey note."}]}')"

echo "$WRITE"
# _call.sh prints the SSE frame (`event: message` + `data: {...}`); parse the
# data line only.
ID="$(printf '%s' "$WRITE" | sed -n 's/^data: //p' | python3 -c '
import json, sys
data = json.load(sys.stdin)
result = data.get("result") or {}
for block in result.get("content") or []:
    if block.get("type") == "text":
        print(json.loads(block["text"]).get("document_id", ""))
        break
')"
[ -n "$ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }

# Look it up cold: id in, whole document out — no search, no title match.
"$HERE/read_document.sh" "$ID"
