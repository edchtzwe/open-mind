#!/usr/bin/env bash
# 12_rename.sh — change a wiki's name and a document's title, title only.
#
# The agent watches the raw responses: the wiki keeps its id and documents
# after the rename, the document keeps its id and sections, and each rename
# leaves exactly one line in the root log.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

jget() {
  sed -n 's/^data: //p' | python3 -c '
import json, sys
path = sys.argv[1].split(".")
data = json.load(sys.stdin)
for block in (data.get("result") or {}).get("content") or []:
    if block.get("type") == "text":
        value = json.loads(block["text"])
        for key in path:
            value = value[int(key)] if isinstance(value, list) else value[key]
        print("" if value is None else value)
        break
' "$1"
}

# Self-seed: one wiki, one document.
"$HERE/create_wiki.sh" journeys-rename

CRANE="$("$HERE/write_document.sh" \
  wiki=journeys-rename \
  title='Harbour Crane Log' \
  sections:='[
    {"position":1,"heading":"Daily check","body":"Top up the crane lubrication every Tuesday before the first lift."},
    {"position":2,"heading":"Incident","body":"A dropped load on the east apron, no injuries, reported to the supervisor."}
  ]' \
  log_entry='Recorded the harbour crane log.' \
  progress:='{"slug":"harbour-crane-log","sections":[{"position":1,"heading":"What changed","body":"Added the crane log."}]}')"
echo "$CRANE"
CRANE_ID="$(printf '%s' "$CRANE" | jget document_id)"
[ -n "$CRANE_ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }
CRANE_PROGRESS_ID="$(printf '%s' "$CRANE" | jget progress_document_id)"
LOG_ID="$(printf '%s' "$CRANE" | jget log_document_id)"

# Seed a second wiki and a second document so name conflicts are real.
"$HERE/create_wiki.sh" journeys-rename-taken
TIDE="$("$HERE/write_document.sh" \
  wiki=journeys-rename \
  title='Tide Table' \
  sections:='[{"position":1,"heading":"High water","body":"High water is one hour after the harbour gate opens."}]' \
  log_entry='Recorded the tide table.' \
  progress:='{"slug":"tide-table","sections":[{"position":1,"heading":"What changed","body":"Added the tide table."}]}')"
echo "$TIDE"
TIDE_ID="$(printf '%s' "$TIDE" | jget document_id)"
[ -n "$TIDE_ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }

echo "--- sad paths: renaming onto what is taken or untouchable"
"$HERE/expect_refusal.sh" rename_wiki "a live wiki named" "wiki=journeys-rename" "new_name=journeys-rename-taken"
"$HERE/expect_refusal.sh" rename_wiki "no live wiki named" "wiki=no-such-wiki" "new_name=whatever"
"$HERE/expect_refusal.sh" rename_document "a live document titled" "document_id:=$CRANE_ID" "new_title=Tide Table"
"$HERE/expect_refusal.sh" rename_document "progress documents are history" "document_id:=$CRANE_PROGRESS_ID" "new_title=No"
"$HERE/expect_refusal.sh" rename_document "system-only" "document_id:=$LOG_ID" "new_title=No"
"$HERE/expect_refusal.sh" rename_document "no live document with id 99999" "document_id:=99999" "new_title=No"
"$HERE/expect_refusal.sh" rename_document "new_title: must not be empty" "document_id:=$CRANE_ID" "new_title=   "

echo "--- renaming wiki journeys-rename to harbour-crane"
"$HERE/rename_wiki.sh" journeys-rename harbour-crane
"$HERE/list_wikis.sh"

echo "--- renaming document $CRANE_ID to 'Crane Service Log'"
"$HERE/rename_document.sh" "$CRANE_ID" 'Crane Service Log'
"$HERE/list_documents.sh" harbour-crane
"$HERE/read_document.sh" "$CRANE_ID"

echo "--- renaming to the same title is a no-op"
"$HERE/rename_document.sh" "$CRANE_ID" 'Crane Service Log'

echo "--- sad paths: conflicts held by deleted rows are still refused"
"$HERE/delete_wiki.sh" journeys-rename-taken
"$HERE/expect_refusal.sh" rename_wiki "a deleted wiki named" "wiki=harbour-crane" "new_name=journeys-rename-taken"
"$HERE/delete_document.sh" "$TIDE_ID"
"$HERE/expect_refusal.sh" rename_document "a deleted document titled" "document_id:=$CRANE_ID" "new_title=Tide Table"
"$HERE/expect_refusal.sh" rename_document "no live document with id $TIDE_ID" "document_id:=$TIDE_ID" "new_title=No"

# One root log line per real rename.
"$HERE/log_recall.sh" 20
