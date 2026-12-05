#!/usr/bin/env bash
# 04_absent_fact.sh — ask for something the store does not contain.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# Self-seed one known fact so "absent" is a real state, not an empty store,
# then ask for the thing nobody wrote down.
"$HERE/create_wiki.sh" journeys-absent
"$HERE/write_document.sh" \
  wiki=journeys-absent \
  title='Tide Table 2026' \
  sections:='[{"position":1,"heading":"High water","body":"High water at the north pier is 06:40 and 19:05 on weekdays."}]' \
  log_entry='Recorded the 2026 tide table for the north pier.' \
  progress:='{"slug":"tide-table-2026","sections":[{"position":1,"heading":"What changed","body":"Added the tide table."}]}'

sleep 5  # let the embed worker catch up before searching

# Absent on purpose: the fuel dock's schedule was never written.
"$HERE/semantic_search.sh" "fuel dock opening hours" journeys-absent
