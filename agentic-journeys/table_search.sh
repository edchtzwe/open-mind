#!/usr/bin/env bash
# table_search.sh <wiki_id> [contains]
set -euo pipefail
args=("wiki_id:=${1:?usage: table_search.sh <wiki_id> [contains]}")
[ $# -ge 2 ] && args+=("contains=$2")
exec "$(dirname "$0")/_call.sh" table_search "${args[@]}"
