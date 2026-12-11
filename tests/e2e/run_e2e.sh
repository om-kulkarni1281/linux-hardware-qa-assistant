#!/usr/bin/env bash
# Starts the real server, runs the browser-level E2E suite against it, stops the server.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(cd "$HERE/../.." && pwd)"
PORT="${PORT:-8765}"
cd "$HERE"; [ -d node_modules ] || npm install --silent --no-audit --no-fund
cd "$ROOT"
env -u GEMINI_API_KEY -u GOOGLE_API_KEY PYTHONPATH="$ROOT" python3 -m hwassist serve --port "$PORT" >/tmp/hwassist-e2e.log 2>&1 &
SRV=$!; trap 'kill $SRV 2>/dev/null || true' EXIT
for i in $(seq 1 50); do curl -fs "http://127.0.0.1:$PORT/health" >/dev/null && break; sleep 0.2; done
cd "$HERE"; BASE_URL="http://127.0.0.1:$PORT" node frontend.test.mjs
