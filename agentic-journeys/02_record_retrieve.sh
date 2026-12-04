#!/usr/bin/env bash
# 02_record_retrieve.sh — write something down, then find it with different words.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Self-seed: one write, then a search phrased unlike anything written.
"$HERE/create_wiki.sh" journeys
"$HERE/write_document.sh" \
  wiki=journeys \
  title='Harbour Crane Maintenance' \
  sections:='[{"position":1,"heading":"Daily check","body":"The harbour crane needs its lubrication topped up every Tuesday before the first lift."}]' \
  log_entry='Recorded the harbour crane maintenance routine.' \
  progress:='{"slug":"harbour-crane","sections":[{"position":1,"heading":"What changed","body":"Added the harbour crane note."}]}'

# Give the embed worker a chance to catch up; the output shows whatever is
# true when the search runs.
sleep 5

# Different words than were written: "crane upkeep schedule" vs
# "lubrication topped up every Tuesday".
"$HERE/semantic_search.sh" "crane upkeep schedule" journeys
