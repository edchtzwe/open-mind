#!/usr/bin/env bash
# openmind-supervisor.sh — restart-on-exit loop for hosts with no init system
# (containers). systemd hosts should install deploy/openmind.service instead.
#
# Usage:  nohup deploy/openmind-supervisor.sh >> openmind-server.out 2>&1 &
# Stop:   kill the supervisor pid first, then the server pid.
set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$REPO/.venv/bin/python"
LOG="$REPO/openmind-server.out"

[ -x "$PY" ] || { echo "openmind-supervisor: missing $PY — create the venv first" >&2; exit 1; }

cd "$REPO" || exit 1
echo "[$(date -Is)] supervisor up (pid $$)"
while true; do
  echo "[$(date -Is)] starting open-mind"
  "$PY" -m openmind.server 2>&1
  rc=$?
  echo "[$(date -Is)] open-mind exited rc=$rc — restarting in 3s"
  sleep 3
done
