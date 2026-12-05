#!/usr/bin/env bash
# semantic_search.sh <query> [wiki] [limit] [offset] [min_score]
set -euo pipefail
args=("query=${1:?usage: semantic_search.sh <query> [wiki] [limit] [offset] [min_score]}")
[ $# -ge 2 ] && args+=("wiki=$2")
[ $# -ge 3 ] && args+=("limit:=$3")
[ $# -ge 4 ] && args+=("offset:=$4")
[ $# -ge 5 ] && args+=("min_score:=$5")
exec "$(dirname "$0")/_call.sh" semantic_search "${args[@]}"
