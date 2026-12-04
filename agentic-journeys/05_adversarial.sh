#!/usr/bin/env bash
# 05_adversarial.sh — ask phrased unlike anything in the store.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Self-seed a plain fact, then interrogate it with wording that shares no
# vocabulary with what was written.
"$HERE/create_wiki.sh" journeys-adversarial
"$HERE/write_document.sh" \
  wiki=journeys-adversarial \
  title='Warehouse Temperature Policy' \
  sections:='[{"position":1,"heading":"Cold chain","body":"The frozen goods bay must stay at minus eighteen degrees Celsius or colder at all times."}]' \
  log_entry='Recorded the warehouse temperature policy.' \
  progress:='{"slug":"warehouse-temperature","sections":[{"position":1,"heading":"What changed","body":"Added the temperature policy."}]}'

sleep 5  # let the embed worker catch up before searching

"$HERE/semantic_search.sh" "how cold does the freezer bay need to stay" journeys-adversarial
"$HERE/fts_search.sh" "freezer" journeys-adversarial
