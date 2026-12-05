#!/usr/bin/env bash
# 01_orient.sh — find out what knowledge this store holds before touching it.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

"$HERE/list_wikis.sh"
"$HERE/list_documents.sh"
"$HERE/log_recall.sh" 10
