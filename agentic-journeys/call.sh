#!/usr/bin/env bash
# call.sh — one MCP tools/call. Raw response body on stdout, nothing added.
# Usage: ./call.sh <tool> '<json arguments>'
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
RUN="$(ls -d "$REPO"/agentic-journeys/runs/*/ 2>/dev/null | tail -1)"
[ -n "$RUN" ] || { echo "no run; start ./serve.sh first" >&2; exit 1; }
URL="http://127.0.0.1:$(cat "$RUN/port")/mcp"
TOOL="${1:?usage: call.sh <tool> '<json>'}"
if [ $# -ge 2 ]; then ARGS="$2"; else ARGS='{}'; fi

H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')

SID=$(curl -s -D - -o /dev/null -X POST "$URL" "${H[@]}" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}' \
  | grep -i '^mcp-session-id:' | tr -d '\r' | cut -d' ' -f2)

curl -s -X POST "$URL" "${H[@]}" -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' > /dev/null

curl -s -X POST "$URL" "${H[@]}" -H "Mcp-Session-Id: $SID" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"$TOOL\",\"arguments\":$ARGS}}" \
  | tee -a "$RUN/calls.log"
