#!/usr/bin/env bash
# semantic_search.sh <query> [wiki]
set -euo pipefail
args=("query=${1:?usage: semantic_search.sh <query> [wiki]}")
[ $# -ge 2 ] && args+=("wiki=$2")
exec "$(dirname "$0")/_call.sh" semantic_search "${args[@]}"
