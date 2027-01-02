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

find_python() {
  for p in "$DATA_DIR/venv/Scripts/python.exe" "$DATA_DIR/venv/bin/python"; do
    if [ -f "$p" ]; then echo "$p"; return; fi
  done
}

# After an update the previous version may still be running: replace it.
VERSION="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$DIR/app.py")"
if healthy; then
  RUNNING="$(curl -s -m 2 "$URL/api/health" | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p')"
  if [ "$(printf '%s\n' "$VERSION" "$RUNNING" | sort -V | tail -n 1)" = "$RUNNING" ]; then
    echo "Already running: $URL (version $RUNNING)"
    exit 0
  fi
  echo "Replacing running version $RUNNING with $VERSION ..."
  # Only processes started from this viewer's own venv
  ps -eo pid=,args= 2>/dev/null | while read -r pid args; do
    case "$args" in "$DATA_DIR/venv/"*app.py*) kill "$pid" 2>/dev/null || true ;; esac
  done
  for _ in $(seq 1 10); do healthy || break; sleep 1; done
  if healthy; then
    echo "Could not stop the old version on port $PORT. Stop it by hand, then run this script again." >&2
    exit 1
  fi
fi

install_packages() {
  if command -v uv >/dev/null 2>&1; then
    uv pip install --python "$PY" -r "$DIR/requirements.txt"
  else
    "$PY" -m pip install --quiet --disable-pip-version-check -r "$DIR/requirements.txt"
  fi && cp "$DIR/requirements.txt" "$DATA_DIR/venv/requirements.txt"
}
PY="$(find_python)"
if [ -z "$PY" ]; then
  echo "First run: creating venv in $DATA_DIR/venv ..."
  if { if command -v uv >/dev/null 2>&1; then uv venv "$DATA_DIR/venv"; else python3 -m venv "$DATA_DIR/venv"; fi; } \
      && PY="$(find_python)" && install_packages; then :; else
    rm -rf "$DATA_DIR/venv"   # a half-made venv would break the next start
    echo "Could not set up Python. Install uv, or python3-venv (Debian/Ubuntu: apt install python3-venv), and check the network." >&2
    exit 1
  fi
elif ! cmp -s "$DIR/requirements.txt" "$DATA_DIR/venv/requirements.txt"; then
  echo "Updating Python packages ..."
  install_packages || echo "Package update failed (offline?); continuing with the installed versions." >&2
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
