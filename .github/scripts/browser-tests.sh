#!/usr/bin/env bash
# The browser tests of what a student cannot do without: signing in, asking, reading the answer, stopping it.
#
# Usage: browser-tests.sh OUTPUT_DIR
# Runs the real app on this machine with a scripted model: no keys, and no address outside it. Needs Docker, the
# backend's and the tutor's packages, `pip install -e . --no-deps`, web/node_modules, and Playwright's Chromium
# and WebKit. OUTPUT_DIR gets results.json, the log of each program, and the screenshots and traces of failures.
set -euo pipefail

mkdir -p "$1"
output="$(cd "$1" && pwd)"
cd "$(dirname "$0")/../.."

python scripts/dev_setup.py
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  # Made a moment ago for this machine only, and still nothing to print.
  sed -nE "s/^[A-Z_]*(PASSWORD|SECRET|KEY)='?([^']*)'?$/::add-mask::\2/p" .env.local
fi

(cd web && npm run build)
rm -rf web/test-results

export OUTPUT="$output" PLAYWRIGHT_JSON_OUTPUT_NAME="$output/results.json"
exec python tests/e2e/browser_stack.py --logs "$output/logs" -- bash -c '
  code=0
  (cd web && npm run test:e2e -- --reporter=list,json) || code=$?
  python tests/e2e/clean_artifacts.py web/test-results "$OUTPUT/failures" || code=1
  exit "$code"
'
