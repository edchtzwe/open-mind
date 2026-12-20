#!/usr/bin/env bash
# restore_document.sh <document_id> — restore a soft-deleted document and its sections.
set -euo pipefail
exec "$(dirname "$0")/_call.sh" restore_document "document_id:=${1:?usage: restore_document.sh <document_id>}"
