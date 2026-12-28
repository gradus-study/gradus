#!/usr/bin/env bash
# Run every dead-code check against a base branch, list all problems, then fail if there were any.
# Usage: bash scripts/checks/local_dead_code.sh [base, default origin/main]
# Needs the Python development dependencies (ruff, vulture) and Node.js with web/node_modules;
# without npm on the PATH, knip runs in the node:22.23.4-slim image under Podman.
set -uo pipefail

base="${1:-origin/main}"
cd "$(git rev-parse --show-toplevel)" || exit 2
failed=()

check() {
  local name=$1
  shift
  echo "== $name"
  "$@" || failed+=("$name")
}

ruff_check() {
  local ruff=(ruff) wanted actual
  command -v ruff >/dev/null || ruff=(python -m ruff)
  # The same version as CI, or the two can disagree on what to report.
  wanted=$(grep -om1 'ruff==[0-9.]*' .github/workflows/ci.yml | cut -d= -f3)
  actual=$("${ruff[@]}" --version 2>/dev/null | awk '{print $2}')
  if [ -z "$actual" ]; then
    echo "没有 ruff：pip install ruff==$wanted" >&2
    return 1
  elif [ "$actual" != "$wanted" ]; then
    echo "本机 ruff 是 $actual，CI 用 $wanted：pip install ruff==$wanted" >&2
    return 1
  fi
  "${ruff[@]}" check deeptutor tutor scripts
}

vulture_check() {
  if ! python -c 'import vulture' 2>/dev/null; then
    echo "没有 vulture：pip install $(grep -x 'vulture==.*' requirements/dev.txt)，或装好开发依赖。" >&2
    return 1
  fi
  python scripts/checks/dead_symbols.py --base-ref "$base"
}

knip_check() {
  if [ ! -d web/node_modules ]; then
    echo "web/node_modules 不存在：在 web/ 里运行 npm ci（没有 npm 时用 node:22.23.4-slim 镜像运行）。" >&2
    return 1
  elif command -v npm >/dev/null; then
    npm --prefix web run --silent knip
  elif ! command -v podman >/dev/null; then
    echo "没有 npm，也没有 Podman：装 Node.js 22，或装 Podman 后重跑。" >&2
    return 1
  else
    # Read-only and offline: knip only reads the sources and the installed packages.
    podman run --rm --pull=never --network none --userns=keep-id -v "$PWD:$PWD:ro" -w "$PWD/web" \
      docker.io/library/node:22.23.4-slim npm run --silent knip
  fi
}

check "ruff：没用的局部变量和 import" ruff_check
check "后端测试：新增等待、时钟和随机数" python scripts/checks/test_determinism.py --base-ref "$base"
check "knip：前端没人用的文件和依赖" knip_check
check "入口清单" python scripts/checks/entrypoints.py
check "基线只减不增" python scripts/checks/baselines.py --base-ref "$base"
check "vulture：后端只被测试调用的函数、类、方法" vulture_check
check "转发文件" python scripts/checks/forwarding_modules.py --base-ref "$base"
check "脚本登记" python scripts/checks/registered_scripts.py --base-ref "$base"

echo
if [ ${#failed[@]} -eq 0 ]; then
  echo "死代码检查全部通过（对比 $base）。"
  exit 0
fi
echo "死代码检查没通过（对比 $base），按上面各项的提示改："
printf '  - %s\n' "${failed[@]}"
exit 1
