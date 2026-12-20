#!/usr/bin/env bash
# rename_wiki.sh <name|id> <new_name> — rename a live wiki, title only.
set -euo pipefail
WIKI="${1:?usage: rename_wiki.sh <name|id> <new_name>}"
NAME="${2:?usage: rename_wiki.sh <name|id> <new_name>}"
case "$WIKI" in
  ''|*[!0-9]*) exec "$(dirname "$0")/_call.sh" rename_wiki "wiki=$WIKI" "new_name=$NAME" ;;
  *)           exec "$(dirname "$0")/_call.sh" rename_wiki "wiki:=$WIKI" "new_name=$NAME" ;;
esac
