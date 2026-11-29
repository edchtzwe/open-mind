#!/usr/bin/env bash
# _call.sh <tool> [key=value | key:=json ...] — one MCP tools/call, raw response.
# key=value sends a string; key:=json sends anything (numbers, arrays, objects).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RUN="$(ls -d "$REPO"/agentic-journeys/runs/*/ 2>/dev/null | tail -1)"
[ -n "$RUN" ] || { echo "no run yet; start ./serve.sh first" >&2; exit 1; }
[ -f "$RUN/port" ] || { echo "no port file in $RUN" >&2; exit 1; }

URL="http://127.0.0.1:$(cat "$RUN/port")/mcp"
TOOL="${1:?usage: _call.sh <tool> [key=value ...]}"
shift || true

ARGS=$(python3 - "$@" <<'PY'
import json, sys
args = {}
for pair in sys.argv[1:]:
    if ':=' in pair:
        key, value = pair.split(':=', 1)
        args[key] = json.loads(value)
    else:
        key, value = pair.split('=', 1)
        args[key] = value
print(json.dumps(args))
PY
)

SID="$(cat "$RUN/sid" 2>/dev/null || true)"
[ -n "$SID" ] || SID="$("$HERE/session.sh" | tail -1)"

curl -s -X POST "$URL" \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -H "Mcp-Session-Id: $SID" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"$TOOL\",\"arguments\":$ARGS}}" \
  | tee -a "$RUN/calls.log"
