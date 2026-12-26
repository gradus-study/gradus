#!/usr/bin/env bash
# Run the existing offline suites with coverage and check changed executable lines.
set -euo pipefail

base="${1:-origin/main}"
reports="$(mktemp -d "$HOME/.cache/gradus-diff-coverage.XXXXXX")"
backend_data="$reports/.coverage.backend.local"
tutor_data="$reports/.coverage.tutor"
mkdir -p "$reports/node-cache" "$reports/npm-web" "$reports/npm-chat" "$reports/chat-engine-dist"

echo "覆盖率报告保存在：$reports"

COVERAGE_FILE="$backend_data" COVERAGE_CORE=sysmon \
  bash .github/scripts/backend-tests.sh 1/1 -p pytest_cov -n 3 -m "not wall_clock" \
  --cov=deeptutor --cov-report=

set +e
COVERAGE_FILE="$backend_data" COVERAGE_CORE=sysmon \
  bash .github/scripts/backend-tests.sh 1/1 -p pytest_cov -m wall_clock \
  --cov=deeptutor --cov-report= --cov-append
backend_wall_clock_status=$?
set -e
if [ "$backend_wall_clock_status" -ne 0 ]; then
  exit "$backend_wall_clock_status"
fi

(
  cd tutor
  export PYTHONPATH="tests/stubs:$PWD"
  export NO_PROXY="localhost,127.0.0.1,testserver"
  export COVERAGE_FILE="$tutor_data"
  export COVERAGE_CORE=sysmon
  python -m pytest -q -p no:cacheprovider -p pytest_cov -n 3 -m "not wall_clock" \
    --cov=plugin --cov=service --cov-report= tests
  python -m pytest -q -p no:cacheprovider -p pytest_cov -m wall_clock \
    --cov=plugin --cov=service --cov-report= --cov-append tests
  for gate in gates/*/; do
    python -m pytest -q -p no:cacheprovider -p pytest_cov \
      --cov=plugin --cov=service --cov-report= --cov-append "$gate"
  done
)

podman run --rm --pull=never -v "$PWD:/workspace:ro" \
  -v "$reports/npm-web:/workspace/web/node_modules" -v "$reports:/reports" \
  -v "$reports/node-cache:/root/.npm" -w /workspace/web \
  docker.io/library/node:22.23.4-slim sh -c 'set -e
npx --yes npm@11.19.0 ci
./node_modules/.bin/vitest run --coverage --coverage.reporter=lcov \
  --coverage.reportsDirectory=/reports/web-run --shard=1/1
cp /reports/web-run/lcov.info /reports/web.0.lcov'

podman run --rm --pull=never -v "$PWD:/workspace:ro" \
  -v "$reports/npm-chat:/workspace/packages/chat-engine/node_modules" \
  -v "$reports/chat-engine-dist:/workspace/packages/chat-engine/dist" \
  -v "$reports:/reports" -v "$reports/node-cache:/root/.npm" \
  -w /workspace/packages/chat-engine docker.io/library/node:22.23.4-slim sh -c 'set -e
npx --yes npm@11.19.0 ci
COVERAGE_DIR=/reports npm run test:coverage'

python scripts/checks/diff_coverage.py --base "$base" --reports "$reports"
