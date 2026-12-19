#!/usr/bin/env bash
# restore_section.sh <section_id> — restore one soft-deleted section into its kept slot.
set -euo pipefail
exec "$(dirname "$0")/_call.sh" restore_section "section_id:=${1:?usage: restore_section.sh <section_id>}"
