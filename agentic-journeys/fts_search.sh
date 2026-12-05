#!/usr/bin/env bash
# fts_search.sh <query> [wiki] [limit] [offset]
set -euo pipefail
args=("query=${1:?usage: fts_search.sh <query> [wiki] [limit] [offset]}")
[ $# -ge 2 ] && args+=("wiki=$2")
[ $# -ge 3 ] && args+=("limit:=$3")
[ $# -ge 4 ] && args+=("offset:=$4")
exec "$(dirname "$0")/_call.sh" fts_search "${args[@]}"
