#!/usr/bin/env bash
# export_wiki_status.sh <job_id> — poll one queued export job.
set -euo pipefail
exec "$(dirname "$0")/_call.sh" export_wiki_status "job_id:=${1:?usage: export_wiki_status.sh <job_id>}"
