#!/bin/bash
# Upgrade test: create data with a published old version, then start this one.
# Usage: tests/upgrade.sh <folder of the old version> [port]   (creates its own venv, needs network;
#        VENV=<folder> copies an existing one instead)
set -eu
OLD="$(cd "$1" && pwd)"; PORT="${2:-8794}"; NEW="$(cd "$(dirname "$0")/.." && pwd)"
export HOME="$(mktemp -d)" REPORT_VIEWER_PORT="$PORT" REPORT_VIEWER_HOST=127.0.0.1 PYTHONDONTWRITEBYTECODE=1
unset REPORT_VIEWER_DATA_DIR REPORT_VIEWER_TOKEN REPORT_VIEWER_AUTH
U="http://localhost:$PORT"; D="$HOME/.report_viewer"; mkdir -p "$D"
stop() { ps -eo pid=,args= | while read -r p a; do case "$a" in "$D/venv/"*app.py*) kill "$p" 2> /dev/null ;; esac; done; }
trap 'stop; sleep 1; rm -rf "$HOME"' EXIT
post() { curl -s -X POST -H "Content-Type: application/json" "$U$1" -d "$2"; }
check() { if grep -q "$2" <<< "$3"; then echo "ok   $1"; else echo "FAIL $1: ${3:0:200}"; exit 1; fi; }

if [ -n "${VENV:-}" ]; then cp -a "$VENV" "$D/venv"; rm -f "$D/venv/requirements.txt"; else
  python3 -m venv "$D/venv"; "$D/venv/bin/python" -m pip install -q --disable-pip-version-check flask flask-cors markdown-it-py
fi
(cd "$OLD" && nohup "$D/venv/bin/python" app.py > "$D/old.log" 2>&1 &)
for _ in $(seq 20); do curl -s "$U/api/health" > /dev/null && break; sleep 0.5; done
MD="$(post /api/publish '{"title":"Old","format":"md","content":"Old **text** $x^2$"}' | sed -n 's/.*"filename": *"\([^"]*\)".*/\1/p')"
post /api/publish '{"title":"H","format":"html","content":"<html><body><p>Plain</p></body></html>","filename":"plain.html"}' > /dev/null
ID="$(post /api/comments "{\"filename\":\"$MD\",\"text\":\"first\",\"quote\":\"Old text\"}" | sed -n 's/.*"id": *\([0-9]*\).*/\1/p')"; sleep 0.1
post /api/comments "{\"filename\":\"$MD\",\"text\":\"second\"}" > /dev/null
post "/api/comments/$ID/resolve" '{}' > /dev/null
post /api/quiz/result '{"filename":"q","type":"quiz","score":1,"total":2,"quiz_id":"q-v1","answers":[]}' > /dev/null
check "old version runs" '"0.1.0"' "$(curl -s "$U/api/health")"

OUT="$(bash "$NEW/start.sh" 2>&1)"
check "start.sh replaces the running version" "Replacing" "$OUT"
check "new version answers" "$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$NEW/app.py")" "$(curl -s "$U/api/health")"
check "second start does nothing" "Already running" "$(bash "$NEW/start.sh" 2>&1)"
C="$(curl -s "$U/api/comments?filename=$MD")"
check "resolved comment is done" '"status":"done"' "$C"
check "open comment is open" '"status":"open"' "$C"
check "open comment reaches the agent" '"text":"second"' "$(bash "$NEW/scripts/wait-feedback.sh" "$MD" 0 5)"
V="$(curl -s "$U/view/$MD")"
if grep -q 'sandbox=' <<< "$V"; then   # published before 0.1.5
  check "old report opens in the sandbox" "Old <strong>text" "$(curl -s "$U/raw/$MD")"
else
  check "old report opens" "Old <strong>text" "$V"
  check "old report renders formulas" "/static/js/report.js" "$V"
fi
check "quiz result is kept" '"quiz_id":"q-v1"' "$(curl -s "$U/api/quiz/results")"
check "old publish call works" '"revision":2' "$(post /api/publish "{\"title\":\"Old\",\"format\":\"md\",\"content\":\"New\",\"filename\":\"$MD\"}")"
check "republished report can be edited" "/edit/$MD" "$(curl -s "$U/view/$MD")"
check "old version of the report is kept" "Old <strong>text" "$(curl -s "$U/raw/$MD?rev=1")"
check "dashboard lists the reports" "plain.html" "$(curl -s "$U/")"
check "no server errors" "^0$" "$(grep -cE 'Traceback|" 500' "$D/rv.log" || true)"
