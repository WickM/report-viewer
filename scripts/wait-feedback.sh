#!/bin/bash
# Wait for browser feedback on a report, then print it as JSON.
# Usage: wait-feedback.sh <filename> [cursor=0] [max-seconds=3600]
# Exit:  0 feedback or approval, 2 nothing within max-seconds, 1 error
# Run it in the background if your agent is notified when a process exits.
set -u

FILE="${1:-}"; CURSOR="${2:-0}"; MAX="${3:-3600}"
if ! [[ -n "$FILE" && "$CURSOR" =~ ^[0-9]+$ && "$MAX" =~ ^[0-9]+$ ]]; then
  echo "usage: $0 <filename> [cursor] [max-seconds]" >&2; exit 1
fi
DATA_DIR="${REPORT_VIEWER_DATA_DIR:-$HOME/.report_viewer}"
if [ -f "$DATA_DIR/env" ]; then . "$DATA_DIR/env"; fi
URL="${REPORT_VIEWER_URL:-http://localhost:${REPORT_VIEWER_PORT:-8765}}"

END=$((SECONDS + MAX)); FAILS=0
while :; do
  LEFT=$((END - SECONDS))
  if [ "$LEFT" -le 0 ]; then echo "no feedback within ${MAX}s" >&2; exit 2; fi
  WAIT=$((LEFT < 50 ? LEFT : 50))
  if OUT="$(curl -sS -f -m $((WAIT + 10)) -G "$URL/api/feedback" \
      --data-urlencode "filename=$FILE" -d "after=$CURSOR" -d "wait=$WAIT")"; then
    FAILS=0
    # A quote inside comment text is escaped in JSON, so this only matches the field.
    if grep -Eq '"has_feedback": *true' <<< "$OUT"; then echo "$OUT"; exit 0; fi
  else
    FAILS=$((FAILS + 1))
    if [ "$FAILS" -ge 3 ]; then echo "viewer not reachable, report unknown, or an old version is running; run start.sh" >&2; exit 1; fi
    sleep 2
  fi
done
