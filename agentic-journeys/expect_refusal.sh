#!/usr/bin/env bash
# expect_refusal.sh <tool> <expected-fragment> [key=value | key:=json ...]
#
# One tools/call that MUST be refused. Asserts the response carries
# `"isError":true` and a message containing the expected fragment, prints
# just that message, and records `<tool>.rejected` for suite.sh to check
# against the server log. The raw response still lands in calls.log via
# _call.sh; keeping the SSE error out of journey stdout lets suite.sh treat
# every `"isError":true` it sees as an unexpected failure while expected
# refusals are still proved here.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RUN="$(ls -d "$REPO"/agentic-journeys/runs/*/ 2>/dev/null | tail -1)"
[ -n "$RUN" ] || { echo "no run yet; start ./serve.sh first" >&2; exit 1; }

TOOL="${1:?usage: expect_refusal.sh <tool> <expected-fragment> [key=value ...]}"
WANT="${2:?usage: expect_refusal.sh <tool> <expected-fragment> [key=value ...]}"
shift 2

RAW="$("$HERE/_call.sh" "$TOOL" "$@")"
PARSED="$(printf '%s' "$RAW" | python3 -c '
import json, sys
raw = sys.stdin.read()
is_error = False
text = ""
for line in raw.splitlines():
    if not line.startswith("data: "):
        continue
    payload = json.loads(line[6:])
    result = payload.get("result") or {}
    is_error = bool(result.get("isError"))
    for block in result.get("content") or []:
        if block.get("type") == "text":
            text = block.get("text", "")
            break
    break
print(("ERROR" if is_error else "OK") + "\n" + text)
')"
STATUS="${PARSED%%$'\n'*}"
TEXT="${PARSED#*$'\n'}"

if [ "$STATUS" != "ERROR" ]; then
  echo "expected a refusal from $TOOL, got a success:" >&2
  printf '%s\n' "$RAW" >&2
  exit 1
fi
case "$TEXT" in
  *"$WANT"*) ;;
  *) echo "refusal from $TOOL did not mention '$WANT': $TEXT" >&2; exit 1 ;;
esac

echo "$TOOL.rejected" >> "$RUN/expected_refusals.log"
echo "--- expected refusal from $TOOL: $TEXT"
