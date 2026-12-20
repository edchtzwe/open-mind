#!/usr/bin/env bash
# rename_document.sh <document_id> <new_title> — rename a live document, title only.
set -euo pipefail
exec "$(dirname "$0")/_call.sh" rename_document \
  "document_id:=${1:?usage: rename_document.sh <document_id> <new_title>}" \
  "new_title=${2:?usage: rename_document.sh <document_id> <new_title>}"
