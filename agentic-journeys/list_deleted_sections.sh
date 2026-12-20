#!/usr/bin/env bash
# list_deleted_sections.sh [document_id]
set -euo pipefail
args=()
[ $# -ge 1 ] && args+=("document_id:=$1")
exec "$(dirname "$0")/_call.sh" list_deleted_sections "${args[@]}"
