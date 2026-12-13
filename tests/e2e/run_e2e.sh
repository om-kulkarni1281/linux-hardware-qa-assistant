#!/usr/bin/env bash
# Starts the real server on a free port, runs the browser-level E2E suite against it, stops the server.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(cd "$HERE/../.." && pwd)"
PORT="${PORT:-$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')}"
LOG="$(mktemp)"
cd "$HERE"; [ -d node_modules ] || npm install --silent --no-audit --no-fund ${CI:+--omit=optional}  # CI has Chrome; locally a bundled one is used if needed
cd "$ROOT"
env -u GEMINI_API_KEY -u GOOGLE_API_KEY HWA_RATE_PER_MIN=5000 HWA_HW_RATE_PER_MIN=5000 PYTHONPATH="$ROOT" \
  python3 -m hwassist serve --port "$PORT" >"$LOG" 2>&1 &
SRV=$!
trap 'kill $SRV 2>/dev/null || true; wait $SRV 2>/dev/null || true; rm -f "$LOG"' EXIT
for _ in $(seq 1 100); do
  kill -0 $SRV 2>/dev/null || { echo "server exited during startup:"; cat "$LOG"; exit 1; }
  curl -fs "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  sleep 0.1
done
curl -fs "http://127.0.0.1:$PORT/health" >/dev/null || { echo "server did not become healthy:"; cat "$LOG"; exit 1; }
cd "$HERE"; export BASE_URL="http://127.0.0.1:$PORT"
node frontend.test.mjs
node browser.test.mjs
