#!/usr/bin/env bash
# list_documents.sh [wiki]
set -euo pipefail
args=()
[ $# -ge 1 ] && args+=("wiki=$1")
exec "$(dirname "$0")/_call.sh" list_documents "${args[@]}"
