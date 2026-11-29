#!/usr/bin/env bash
# read_document.sh <document_id> [include_cross_reference_content true|false]
set -euo pipefail
args=("document_id:=${1:?usage: read_document.sh <document_id>}")
[ $# -ge 2 ] && args+=("include_cross_reference_content:=$2")
exec "$(dirname "$0")/_call.sh" read_document "${args[@]}"
