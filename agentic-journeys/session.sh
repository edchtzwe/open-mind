#!/usr/bin/env bash
# session.sh — open one MCP session, print its id, keep it in the run dir.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RUN="$(ls -d "$REPO"/agentic-journeys/runs/*/ 2>/dev/null | tail -1)"
[ -n "$RUN" ] || { echo "no run yet; start ./serve.sh first" >&2; exit 1; }

URL="http://127.0.0.1:$(cat "$RUN/port")/mcp"
H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')

SID=$(curl -s -D - -o /dev/null -X POST "$URL" "${H[@]}" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}' \
  | grep -i '^mcp-session-id:' | tr -d '\r' | cut -d' ' -f2)

[ -n "$SID" ] || { echo "server returned no session id" >&2; exit 1; }

curl -s -X POST "$URL" "${H[@]}" -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' > /dev/null

echo "$SID" > "$RUN/sid"
echo "$SID"
