#!/usr/bin/env bash
# create_wiki.sh <name>
set -euo pipefail
exec "$(dirname "$0")/_call.sh" create_wiki "name=${1:?usage: create_wiki.sh <name>}"
