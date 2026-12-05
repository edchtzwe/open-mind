#!/usr/bin/env bash
# serve.sh — boot a throwaway store and keep it up. Ctrl-C stops both.
# Usage: ./serve.sh
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
RUN="$REPO/agentic-journeys/runs/$(date +%Y%m%dT%H%M%S)"
mkdir -p "$RUN"

PORT=$("$REPO/.venv/bin/python" -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')

cat > "$RUN/config.toml" <<EOF
[store]
path = "$RUN/open-mind.db"

[embedding]
model = "BAAI/bge-base-en-v1.5"
cache_path = "$REPO/.fastembed_cache"
openrouter_model = ""

[server]
host = "127.0.0.1"
port = $PORT

[logging]
level = "INFO"
format = "json"
sink = "stderr"

[worker]
queue_path = "$RUN/huey.sqlite3"
EOF

echo "$PORT" > "$RUN/port"
echo "run: $RUN"
echo "url: http://127.0.0.1:$PORT/mcp"

cd "$RUN"
export PYTHONPATH="$REPO/src"
"$REPO/.venv/bin/python" -m openmind.server >> "$RUN/server.log" 2>&1 &
"$REPO/.venv/bin/python" -m openmind.worker >> "$RUN/worker.log" 2>&1 &
trap 'kill $(jobs -p) 2>/dev/null || true' EXIT

wait
