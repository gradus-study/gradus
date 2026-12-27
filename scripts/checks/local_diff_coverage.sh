#!/usr/bin/env bash
# Run the existing offline suites with coverage and check changed executable lines.
set -euo pipefail

base="${1:-origin/main}"
reports="$(mktemp -d "$HOME/.cache/gradus-diff-coverage.XXXXXX")"
backend_data="$reports/.coverage.backend.local"
tutor_data="$reports/.coverage.tutor"
web_source="$reports/web-source"
git_common_dir="$(git rev-parse --path-format=absolute --git-common-dir)"
git_binary="$(readlink -f "$(command -v git)")"
git_mounts=(-v "$git_binary:/usr/local/bin/git:ro")
if [[ "$git_binary" == /nix/store/* ]]; then
  git_mounts+=(-v /nix/store:/nix/store:ro)
fi
mkdir -p "$reports/node-cache" "$reports/npm-web" "$reports/npm-chat" "$reports/chat-engine-dist"
cp -a web "$web_source"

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

podman run --rm --pull=never -e COVERAGE_BASE="$base" -v "$PWD:$PWD:ro" \
  -v "$web_source:$PWD/web" -v "$git_common_dir:$git_common_dir:ro" \
  "${git_mounts[@]}" -v "$reports/npm-web:$PWD/web/node_modules" -v "$reports:/reports" \
  -v "$reports/node-cache:/root/.npm" -w "$PWD/web" \
  docker.io/library/node:22.23.4-slim sh -c 'set -e
npx --yes npm@11.19.0 ci
NODE_TEST_COVERAGE_FILE=/reports/web-node.lcov npm run test:node
./node_modules/.bin/vitest run --coverage --coverage.reporter=json \
  --coverage.reportsDirectory=/reports/web-run --shard=1/1
cp /reports/web-run/coverage-final.json /reports/web.0.json
mapfile -d "" changed_paths < <(git diff --name-only -z --diff-filter=ACMR "$COVERAGE_BASE" -- web)
sources=()
for source in "${changed_paths[@]}"; do
  case "$source" in
    *.js|*.jsx|*.mjs|*.ts|*.tsx|*.mts) sources+=("${source#web/}") ;;
  esac
done
if [ "${#sources[@]}" -gt 0 ]; then
  node ../scripts/checks/comment_only_lines.mjs /reports/comment-only-lines-web.json "${sources[@]}"
else
  printf "{}\\n" > /reports/comment-only-lines-web.json
fi'

podman run --rm --pull=never -e COVERAGE_BASE="$base" -v "$PWD:/workspace:ro" \
  -v "$reports/npm-chat:/workspace/packages/chat-engine/node_modules" \
  -v "$reports/chat-engine-dist:/workspace/packages/chat-engine/dist" \
  -v "$reports:/reports" -v "$reports/node-cache:/root/.npm" \
  -w /workspace/packages/chat-engine docker.io/library/node:22.23.4-slim sh -c 'set -e
npx --yes npm@11.19.0 ci
COVERAGE_DIR=/reports npm run test:coverage
mapfile -d "" changed_paths < <(git diff --name-only -z --diff-filter=ACMR "$COVERAGE_BASE" -- packages/chat-engine/src)
sources=()
for source in "${changed_paths[@]}"; do
  case "$source" in
    *.js|*.jsx|*.mjs|*.ts|*.tsx|*.mts) sources+=("${source#packages/chat-engine/}") ;;
  esac
done
if [ "${#sources[@]}" -gt 0 ]; then
  node ../../scripts/checks/comment_only_lines.mjs /reports/comment-only-lines-chat-engine.json "${sources[@]}"
else
  printf "{}\\n" > /reports/comment-only-lines-chat-engine.json
fi'

echo "本机没有运行 CI 的 runtime-integration 和 security-guard 两个任务。只由它们测到的代码（Redis 协调、TypeScript 引擎、安全防护）在这里显示未覆盖，以 CI 为准。"
python scripts/checks/diff_coverage.py --base "$base" --reports "$reports"
