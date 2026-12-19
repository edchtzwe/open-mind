#!/usr/bin/env bash
# 11_restore.sh — put back what was taken out: deleted listings, then restore.
#
# Two wikis keep the two restore routes separate, so neither can mask the
# other:
#   journeys-restore-wiki — restore_wiki brings the whole subtree back,
#     including the section deleted before the wiki was, and restoring the
#     wiki again is refused (a live wiki has nothing to restore).
#   journeys-restore-doc — restore_document brings its wiki row back without
#     its siblings; the sibling and its section wait for their own restores.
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

# === journeys-restore-wiki: restore_wiki brings the whole subtree back ===
"$HERE/create_wiki.sh" journeys-restore-wiki

CRANE="$("$HERE/write_document.sh" \
  wiki=journeys-restore-wiki \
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
  wiki=journeys-restore-wiki \
  title='Berth Notes' \
  sections:='[{"position":1,"heading":"Tide","body":"Berth four is unusable two hours either side of low tide."}]' \
  log_entry='Recorded the berth notes.' \
  progress:='{"slug":"berth-notes","sections":[{"position":1,"heading":"What changed","body":"Added the berth notes."}]}')"
echo "$BERTH"
BERTH_ID="$(printf '%s' "$BERTH" | jget document_id)"
[ -n "$BERTH_ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }

READ="$("$HERE/read_document.sh" "$CRANE_ID")"
echo "$READ"
SECTION_ID="$(printf '%s' "$READ" | jget sections.1.id)"
[ -n "$SECTION_ID" ] || { echo "could not read the second section id out of the read response" >&2; exit 1; }

echo "--- sad paths: restoring what cannot be restored"
"$HERE/expect_refusal.sh" restore_wiki "already live" "wiki=journeys-restore-wiki"
"$HERE/expect_refusal.sh" restore_document "already live" "document_id:=$CRANE_ID"
"$HERE/expect_refusal.sh" restore_section "already live" "section_id:=$SECTION_ID"
"$HERE/expect_refusal.sh" restore_wiki "no wiki named" "wiki=no-such-wiki"
"$HERE/expect_refusal.sh" restore_document "no document with id 99999" "document_id:=99999"
"$HERE/expect_refusal.sh" restore_section "no section with id 99999" "section_id:=99999"

echo "--- deleting section $SECTION_ID"
"$HERE/delete_section.sh" "$SECTION_ID"
echo "--- deleted sections of document $CRANE_ID"
"$HERE/list_deleted_sections.sh" "$CRANE_ID"

echo "--- deleting document $BERTH_ID"
"$HERE/delete_document.sh" "$BERTH_ID"
echo "--- deleted documents"
"$HERE/list_deleted_documents.sh"

echo "--- deleting wiki journeys-restore-wiki"
"$HERE/delete_wiki.sh" journeys-restore-wiki
echo "--- deleted wikis"
"$HERE/list_deleted_wikis.sh"
echo "--- deleted documents"
"$HERE/list_deleted_documents.sh"

echo "--- sad paths: restoring with the chain still down"
"$HERE/expect_refusal.sh" restore_section "restore the document first" "section_id:=$SECTION_ID"
"$HERE/expect_refusal.sh" restore_document "progress documents are history" "document_id:=$CRANE_PROGRESS_ID"
"$HERE/expect_refusal.sh" restore_document "already live" "document_id:=$LOG_ID"

# A wiki restore brings everything under it back, including the section
# deleted before the wiki was.
echo "--- restoring wiki journeys-restore-wiki"
"$HERE/restore_wiki.sh" journeys-restore-wiki
echo "--- restoring it again is refused"
"$HERE/expect_refusal.sh" restore_wiki "already live" "wiki=journeys-restore-wiki"
echo "--- restoring a document that came back with the wiki is refused"
"$HERE/expect_refusal.sh" restore_document "already live" "document_id:=$CRANE_ID"
echo "--- restoring a section that came back with the wiki is refused"
"$HERE/expect_refusal.sh" restore_section "already live" "section_id:=$SECTION_ID"
"$HERE/list_wikis.sh"
"$HERE/list_documents.sh" journeys-restore-wiki
"$HERE/read_document.sh" "$CRANE_ID"
"$HERE/list_deleted_documents.sh"
"$HERE/list_deleted_sections.sh"

# === journeys-restore-doc: restore_document restores its wiki, not siblings ===
"$HERE/create_wiki.sh" journeys-restore-doc

CRANE_B="$("$HERE/write_document.sh" \
  wiki=journeys-restore-doc \
  title='Harbour Crane Log' \
  sections:='[
    {"position":1,"heading":"Daily check","body":"Top up the crane lubrication every Tuesday before the first lift."},
    {"position":2,"heading":"Old supplier","body":"Obsolete note naming a supplier the yard no longer buys from."},
    {"position":3,"heading":"Incident","body":"A dropped load on the east apron, no injuries, reported to the supervisor."}
  ]' \
  log_entry='Recorded the harbour crane log.' \
  progress:='{"slug":"harbour-crane-log","sections":[{"position":1,"heading":"What changed","body":"Added the crane log."}]}')"
echo "$CRANE_B"
CRANE_B_ID="$(printf '%s' "$CRANE_B" | jget document_id)"
[ -n "$CRANE_B_ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }
CRANE_B_PROGRESS_ID="$(printf '%s' "$CRANE_B" | jget progress_document_id)"

BERTH_B="$("$HERE/write_document.sh" \
  wiki=journeys-restore-doc \
  title='Berth Notes' \
  sections:='[{"position":1,"heading":"Tide","body":"Berth four is unusable two hours either side of low tide."}]' \
  log_entry='Recorded the berth notes.' \
  progress:='{"slug":"berth-notes","sections":[{"position":1,"heading":"What changed","body":"Added the berth notes."}]}')"
echo "$BERTH_B"
BERTH_B_ID="$(printf '%s' "$BERTH_B" | jget document_id)"
[ -n "$BERTH_B_ID" ] || { echo "could not read document_id out of the write response" >&2; exit 1; }

READ_B="$("$HERE/read_document.sh" "$CRANE_B_ID")"
echo "$READ_B"
SECTION_B_ID="$(printf '%s' "$READ_B" | jget sections.1.id)"
[ -n "$SECTION_B_ID" ] || { echo "could not read the second section id out of the read response" >&2; exit 1; }

echo "--- deleting section $SECTION_B_ID"
"$HERE/delete_section.sh" "$SECTION_B_ID"
echo "--- deleting document $BERTH_B_ID"
"$HERE/delete_document.sh" "$BERTH_B_ID"
echo "--- deleting wiki journeys-restore-doc"
"$HERE/delete_wiki.sh" journeys-restore-doc
echo "--- deleted wikis"
"$HERE/list_deleted_wikis.sh"
echo "--- deleted documents"
"$HERE/list_deleted_documents.sh"

echo "--- sad paths: restoring with the chain still down"
"$HERE/expect_refusal.sh" restore_section "restore the document first" "section_id:=$SECTION_B_ID"
"$HERE/expect_refusal.sh" restore_document "progress documents are history" "document_id:=$CRANE_B_PROGRESS_ID"

# A document restore brings its wiki row back, not its siblings.
echo "--- restoring document $BERTH_B_ID"
"$HERE/restore_document.sh" "$BERTH_B_ID"
echo "--- restoring it again is refused"
"$HERE/expect_refusal.sh" restore_document "already live" "document_id:=$BERTH_B_ID"
echo "--- the sibling document is still deleted; its section still waits for it"
"$HERE/expect_refusal.sh" restore_section "restore the document first" "section_id:=$SECTION_B_ID"
"$HERE/list_wikis.sh"
"$HERE/list_documents.sh" journeys-restore-doc
"$HERE/list_deleted_documents.sh"

echo "--- restoring sibling document $CRANE_B_ID brings its section back"
"$HERE/restore_document.sh" "$CRANE_B_ID"
"$HERE/read_document.sh" "$CRANE_B_ID"
echo "--- restoring a section that came back with its document is refused"
"$HERE/expect_refusal.sh" restore_section "already live" "section_id:=$SECTION_B_ID"
"$HERE/list_documents.sh" journeys-restore-doc
"$HERE/list_deleted_documents.sh"
"$HERE/list_deleted_sections.sh"

# One root log line per delete and per restore.
"$HERE/log_recall.sh" 40
