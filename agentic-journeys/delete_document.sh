#!/usr/bin/env bash
# delete_document.sh <document_id> — soft-delete a document and all its sections.
set -euo pipefail
exec "$(dirname "$0")/_call.sh" delete_document "document_id:=${1:?usage: delete_document.sh <document_id>}"
