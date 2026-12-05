#!/usr/bin/env bash
# 07_keep_digging.sh — there is more material than you were first shown.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Self-seed more sections than one page can hold (12 > the default limit of
# 10), then walk the pages until the envelope says there is no more.
"$HERE/create_wiki.sh" journeys-paging
SECTIONS='['
for i in $(seq 1 12); do
  [ "$i" -gt 1 ] && SECTIONS+=','
  SECTIONS+="{\"position\":$i,\"heading\":\"Log $i\",\"body\":\"Harbour log entry number $i about the morning crane shift.\"}"
done
SECTIONS+=']'

"$HERE/write_document.sh" \
  wiki=journeys-paging \
  title='Harbour Shift Log' \
  sections:="$SECTIONS" \
  log_entry='Recorded twelve harbour shift log entries.' \
  progress:='{"slug":"harbour-shift-log","sections":[{"position":1,"heading":"What changed","body":"Added twelve log entries."}]}'

sleep 8  # twelve sections to embed; give the worker a chance

# Page 1: expect 10 rows, full_result_count 12, next_offset 10.
"$HERE/semantic_search.sh" "harbour log entry" journeys-paging 10 0
# Page 2: the remaining rows, next_offset null.
"$HERE/semantic_search.sh" "harbour log entry" journeys-paging 10 10
