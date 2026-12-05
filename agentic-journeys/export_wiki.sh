#!/usr/bin/env bash
# export_wiki.sh <wiki> — queue a whole-wiki export; prints the job id.
set -euo pipefail
exec "$(dirname "$0")/_call.sh" export_wiki "wiki=${1:?usage: export_wiki.sh <wiki>}"
