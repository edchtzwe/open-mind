#!/usr/bin/env bash
# export_wiki.sh <wiki> [include_content true|false]
set -euo pipefail
args=("wiki=${1:?usage: export_wiki.sh <wiki> [true|false]}")
[ $# -ge 2 ] && args+=("include_content:=$2")
exec "$(dirname "$0")/_call.sh" export_wiki "${args[@]}"
