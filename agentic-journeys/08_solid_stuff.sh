#!/usr/bin/env bash
# 08_solid_stuff.sh — show only what you are confident about, and say what you left out.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Self-seed one strong match and one distant one, then raise the confidence
# bar: at a low threshold both appear, at a high one only the strong match
# survives — and full_result_count shows how many were left out.
"$HERE/create_wiki.sh" journeys-threshold
"$HERE/write_document.sh" \
  wiki=journeys-threshold \
  title='Mooring Rope Inspection' \
  sections:='[{"position":1,"heading":"Weekly check","body":"Inspect the mooring ropes for fraying every week before berthing the ferry."},{"position":2,"heading":"Storage","body":"The paint store is stocked with spare brushes."}]' \
  log_entry='Recorded the mooring rope inspection routine.' \
  progress:='{"slug":"mooring-rope","sections":[{"position":1,"heading":"What changed","body":"Added the rope inspection note."}]}'

sleep 5  # let the embed worker catch up before searching

echo "--- threshold 0.0: everything the model ranks at all"
"$HERE/semantic_search.sh" "when should the ferry ropes be inspected" journeys-threshold 10 0 0.0

echo "--- threshold 0.5: only the confident match"
"$HERE/semantic_search.sh" "when should the ferry ropes be inspected" journeys-threshold 10 0 0.5
