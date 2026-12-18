#!/usr/bin/env bash
# delete_wiki.sh <name|id> — soft-delete a wiki, its documents and their sections.
set -euo pipefail
WIKI="${1:?usage: delete_wiki.sh <name|id>}"
case "$WIKI" in
  ''|*[!0-9]*) exec "$(dirname "$0")/_call.sh" delete_wiki "wiki=$WIKI" ;;
  *)           exec "$(dirname "$0")/_call.sh" delete_wiki "wiki:=$WIKI" ;;
esac
