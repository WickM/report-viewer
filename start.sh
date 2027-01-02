#!/bin/bash
# Report-Viewer - start script (Linux / macOS / Git Bash)
# Creates a venv in the data directory on first run, starts the backend in the
# background and waits until it is healthy. Safe to call when it already runs.
# Settings: REPORT_VIEWER_* variables, persisted in <data dir>/env
set -e
umask 077

DIR="$(cd "$(dirname "$0")" && pwd)"
DATA_DIR="${REPORT_VIEWER_DATA_DIR:-$HOME/.report_viewer}"
mkdir -p "$DATA_DIR"
if [ -f "$DATA_DIR/env" ]; then
  set -a; . "$DATA_DIR/env"; set +a
fi

PORT="${REPORT_VIEWER_PORT:-8765}"
case "${REPORT_VIEWER_HOST:-127.0.0.1}" in
  0.0.0.0|127.0.0.1|localhost|::|::1) CHECK_HOST=localhost ;;
  *) CHECK_HOST="$REPORT_VIEWER_HOST" ;;
esac
URL="http://$CHECK_HOST:$PORT"
LOG="$DATA_DIR/rv.log"
healthy() { curl -s -m 2 "$URL/api/health" 2>/dev/null | grep -q '"status": *"ok"'; }

if healthy; then
  echo "Already running: $URL"
  exit 0
fi

find_python() {
  for p in "$DATA_DIR/venv/Scripts/python.exe" "$DATA_DIR/venv/bin/python"; do
    if [ -f "$p" ]; then echo "$p"; return; fi
  done
}
PY="$(find_python)"
if [ -z "$PY" ]; then
  echo "First run: creating venv in $DATA_DIR/venv ..."
  if command -v uv >/dev/null 2>&1; then
    uv venv "$DATA_DIR/venv"
    PY="$(find_python)"
    uv pip install --python "$PY" -r "$DIR/requirements.txt"
  else
    python3 -m venv "$DATA_DIR/venv"
    PY="$(find_python)"
    "$PY" -m pip install --quiet -r "$DIR/requirements.txt"
  fi
fi

nohup "$PY" "$DIR/app.py" >> "$LOG" 2>&1 &
BACKEND_PID=$!
disown 2>/dev/null || true

for _ in $(seq 1 15); do
  if healthy; then
    echo "Backend running (PID $BACKEND_PID): $URL"
    exit 0
  fi
  sleep 1
done
echo "Backend failed to start - check $LOG"
kill "$BACKEND_PID" 2>/dev/null || true
exit 1
