#!/usr/bin/env bash
# 10_delete_it.sh — take something out for good: section, document, then wiki.
#
# The agent watches the raw responses: after deleting the middle section the
# read still shows positions 1 and 3, with 2 gone and nothing renumbered.
# Every deletion leaves exactly one line in the root log.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

# jget <dotted path> — pull one field out of a raw tools/call response, so the
# script can address the rows it just created. Everything else stays raw.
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

# Self-seed: one wiki, two documents. The first carries three sections so a
# middle one can be removed without emptying the document.
"$HERE/create_wiki.sh" journeys-delete

CRANE="$("$HERE/write_document.sh" \
  wiki=journeys-delete \
  title='Harbour Crane Log' \
  sections:='[
    {"position":1,"heading":"Daily check","body":"Top up the crane lubrication every Tuesday before the first lift."},
    {"position":2,"heading":"Old supplier","body":"Obsolete note naming a supplier the yard no longer buys from."},
    {"position":3,"heading":"Incident","body":"A dropped load on the east apron, no injuries, reported to the supervisor."}
  ]' \
  log_entry='Recorded the harbour crane log.' \
  progress:='{"slug":"harbour-crane-log","sections":[{"position":1,"heading":"What changed","body":"Added the crane log."}]}')"
echo "$CRANE"
CRANE_ID="$(printf '%s' "$CRANE" | jget document_id)"
[ -n "$CRANE_ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }
CRANE_PROGRESS_ID="$(printf '%s' "$CRANE" | jget progress_document_id)"
LOG_ID="$(printf '%s' "$CRANE" | jget log_document_id)"

BERTH="$("$HERE/write_document.sh" \
  wiki=journeys-delete \
  title='Berth Notes' \
  sections:='[{"position":1,"heading":"Tide","body":"Berth four is unusable two hours either side of low tide."}]' \
  log_entry='Recorded the berth notes.' \
  progress:='{"slug":"berth-notes","sections":[{"position":1,"heading":"What changed","body":"Added the berth notes."}]}')"
echo "$BERTH"
BERTH_ID="$(printf '%s' "$BERTH" | jget document_id)"
[ -n "$BERTH_ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }

# Read once so the section ids are on the wire, then remove the middle one.
READ="$("$HERE/read_document.sh" "$CRANE_ID")"
echo "$READ"
SECTION_ID="$(printf '%s' "$READ" | jget sections.1.id)"
[ -n "$SECTION_ID" ] || { echo "could not read the second section id out of the read response" >&2; exit 1; }

# Sad paths: the refusals the agent must be able to read and act on.
echo "--- sad paths: deleting what cannot be deleted"
LOG_READ="$("$HERE/read_document.sh" "$LOG_ID")"
echo "$LOG_READ"
LOG_SECTION_ID="$(printf '%s' "$LOG_READ" | jget sections.0.id)"
[ -n "$LOG_SECTION_ID" ] || { echo "could not read a log section id out of the read response" >&2; exit 1; }
"$HERE/expect_refusal.sh" delete_section "system-only" "section_id:=$LOG_SECTION_ID"
"$HERE/expect_refusal.sh" delete_document "progress documents are insert-only" "document_id:=$CRANE_PROGRESS_ID"
"$HERE/expect_refusal.sh" delete_document "system-only" "document_id:=$LOG_ID"
"$HERE/expect_refusal.sh" delete_document "no live document with id 99999" "document_id:=99999"
"$HERE/expect_refusal.sh" delete_section "no live section with id 99999" "section_id:=99999"
"$HERE/expect_refusal.sh" delete_wiki "no live wiki named" "wiki=no-such-wiki"

echo "--- deleting section $SECTION_ID"
"$HERE/delete_section.sh" "$SECTION_ID"
echo "--- deleting a section that is already deleted is refused"
"$HERE/expect_refusal.sh" delete_section "no live section with id $SECTION_ID" "section_id:=$SECTION_ID"
# Survivors keep their positions: 1 and 3, with 2 gone and no renumbering.
"$HERE/read_document.sh" "$CRANE_ID"

# Remove one document, then the other, then the wiki it lived in.
echo "--- deleting document $BERTH_ID"
"$HERE/delete_document.sh" "$BERTH_ID"
echo "--- deleting it again is refused"
"$HERE/expect_refusal.sh" delete_document "no live document with id $BERTH_ID" "document_id:=$BERTH_ID"
"$HERE/list_documents.sh" journeys-delete

echo "--- deleting document $CRANE_ID"
"$HERE/delete_document.sh" "$CRANE_ID"

echo "--- deleting wiki journeys-delete"
"$HERE/delete_wiki.sh" journeys-delete
echo "--- deleting it again is refused"
"$HERE/expect_refusal.sh" delete_wiki "no live wiki named" "wiki=journeys-delete"
"$HERE/list_wikis.sh"

# One root log line per deletion: section, two documents, wiki.
"$HERE/log_recall.sh" 10
