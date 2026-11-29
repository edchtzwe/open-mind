#!/usr/bin/env bash
# fts_search.sh <query> [wiki]
set -euo pipefail
args=("query=${1:?usage: fts_search.sh <query> [wiki]}")
[ $# -ge 2 ] && args+=("wiki=$2")
exec "$(dirname "$0")/_call.sh" fts_search "${args[@]}"
