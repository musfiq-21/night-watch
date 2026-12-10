#!/usr/bin/env bash
# Runs every test. Used by GitHub Actions; run locally with: bash ci.sh
set -euo pipefail
cd "$(dirname "$0")"
python3 test_parser.py
python3 test_compiler.py
python3 test_fallback.py
PORT=8799 GEMINI_API_KEY= python3 server.py & PID=$!
trap 'kill $PID' EXIT
for i in $(seq 50); do curl -sf localhost:8799/health >/dev/null && break; python3 -c 'import time; time.sleep(0.2)'; done
python3 replay.py night0.json http://127.0.0.1:8799
python3 selftest.py http://127.0.0.1:8799
python3 breakit.py http://127.0.0.1:8799
echo "ALL TESTS PASSED"
