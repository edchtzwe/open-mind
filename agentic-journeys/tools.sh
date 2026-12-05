#!/usr/bin/env bash
# tools.sh — the tool surface, as an agent receives it. Raw response on stdout.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RUN="$(ls -d "$REPO"/agentic-journeys/runs/*/ 2>/dev/null | tail -1)"
[ -n "$RUN" ] || { echo "no run yet; start ./serve.sh first" >&2; exit 1; }

URL="http://127.0.0.1:$(cat "$RUN/port")/mcp"
H=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')

SID="$(cat "$RUN/sid" 2>/dev/null || true)"
[ -n "$SID" ] || SID="$("$HERE/session.sh" | tail -1)"

curl -s -X POST "$URL" "${H[@]}" -H "Mcp-Session-Id: $SID" \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/list"}'
