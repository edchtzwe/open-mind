#!/usr/bin/env bash
# log_recall.sh [limit] [since]
set -euo pipefail
args=()
[ $# -ge 1 ] && args+=("limit:=$1")
[ $# -ge 2 ] && args+=("since=$2")
exec "$(dirname "$0")/_call.sh" log_recall "${args[@]}"
