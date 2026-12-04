#!/usr/bin/env bash
# log_recall.sh [limit] [since] [offset]
set -euo pipefail
args=()
[ $# -ge 1 ] && args+=("limit:=$1")
[ $# -ge 2 ] && args+=("since=$2")
[ $# -ge 3 ] && args+=("offset:=$3")
exec "$(dirname "$0")/_call.sh" log_recall "${args[@]}"
