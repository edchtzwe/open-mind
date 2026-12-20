#!/usr/bin/env bash
# delete_section.sh <section_id> — soft-delete one section, keeping its position slot.
set -euo pipefail
exec "$(dirname "$0")/_call.sh" delete_section "section_id:=${1:?usage: delete_section.sh <section_id>}"
