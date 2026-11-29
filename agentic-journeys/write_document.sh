#!/usr/bin/env bash
# write_document.sh key=value ...  (wiki, title, log_entry, sections:=json, progress:=json)
set -euo pipefail
exec "$(dirname "$0")/_call.sh" write_document "$@"
