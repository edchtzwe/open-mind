#!/usr/bin/env bash
# export_document.sh <document_id>
set -euo pipefail
exec "$(dirname "$0")/_call.sh" export_document "document_id:=${1:?usage: export_document.sh <document_id>}"
