#!/usr/bin/env bash
# restore_wiki.sh <name|id> — restore a soft-deleted wiki, every document in it and their sections.
set -euo pipefail
WIKI="${1:?usage: restore_wiki.sh <name|id>}"
case "$WIKI" in
  ''|*[!0-9]*) exec "$(dirname "$0")/_call.sh" restore_wiki "wiki=$WIKI" ;;
  *)           exec "$(dirname "$0")/_call.sh" restore_wiki "wiki:=$WIKI" ;;
esac
