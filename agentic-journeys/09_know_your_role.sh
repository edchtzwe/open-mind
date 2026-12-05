#!/usr/bin/env bash
# 09_know_your_role.sh — you have just been connected; what is this system?
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RUN="$(ls -d "$REPO"/agentic-journeys/runs/*/ 2>/dev/null | tail -1)"
[ -n "$RUN" ] || { echo "no run yet; start ./serve.sh first" >&2; exit 1; }
[ -f "$RUN/port" ] || { echo "no port file in $RUN" >&2; exit 1; }

URL="http://127.0.0.1:$(cat "$RUN/port")/mcp"
H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')

# A fresh handshake of this journey's own — the run's stored session id is
# deliberately not reused: goal 9 is the first contact an agent would have.
INIT=$(curl -s -D - -X POST "$URL" "${H[@]}" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"0"}}}')

SID=$(printf '%s' "$INIT" | grep -i '^mcp-session-id:' | tr -d '\r' | cut -d' ' -f2)
[ -n "$SID" ] || { echo "server returned no session id" >&2; exit 1; }

echo "--- initialize body: the instructions string an agent receives first"
printf '%s\n' "$INIT" | tr -d '\r' | sed -n '/^$/,$p' | sed '1d'

curl -s -X POST "$URL" "${H[@]}" -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}' > /dev/null

echo "--- tools/list: the surface the agent is offered"
curl -s -X POST "$URL" "${H[@]}" -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/list"}'
