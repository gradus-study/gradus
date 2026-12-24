"""Check that the parts of a split test suite together run every test exactly once.

Lists the tests without running them:
    python scripts/checks/shards.py backend --total 4
    python scripts/checks/shards.py web --total 2     (needs node and web/node_modules)
The backend is listed the way ci.yml runs it: the parallel tests, then the wall_clock ones.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MARKERS = ("not wall_clock", "wall_clock")
NOTHING_COLLECTED = 5


def _output(command: list[str], cwd: Path, allowed: tuple[int, ...] = (0,)) -> str:
    # The caller's interpreter, not whichever python comes first on PATH.
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    result = subprocess.run(
        command, cwd=cwd, env={**os.environ, "PATH": path}, capture_output=True, text=True
    )
    if result.returncode not in allowed:
        raise RuntimeError(f"{' '.join(command)}\n{result.stdout[-2000:]}{result.stderr[-2000:]}")
    return result.stdout


def backend_tests(marker: str, shard: str) -> list[str]:
    """Return the test ids one backend run would execute."""
    script = [".github/scripts/backend-tests.sh", shard, "--collect-only", "-m", marker]
    # A part may hold no wall_clock test; pytest reports that with its own exit code.
    output = _output(["bash", *script], ROOT, (0, NOTHING_COLLECTED))
    return [line for line in output.splitlines() if "::" in line]


def web_tests(shard: str) -> list[str]:
    """Return the tests one vitest run would execute, as file and full name."""
    command = ["npx", "--no-install", "vitest", "list", "--json", f"--shard={shard}"]
    output = _output(command, ROOT / "web")
    tests = json.loads(output[output.index("[\n") if "[\n" in output else output.index("[") :])
    return [f"{test['file']} > {test['name']}" for test in tests]


def problems(whole: list[str], parts: list[list[str]]) -> list[str]:
    """Compare as multisets: some suites use the same test name twice in a file."""
    expected = Counter(whole)
    actual = Counter(test for part in parts for test in part)
    missing = [f"no part runs {test}" for test in (expected - actual).elements()]
    extra = [
        f"run more than once, or not in the suite: {test}"
        for test in (actual - expected).elements()
    ]
    return ([] if whole else ["the whole suite is empty"]) + missing + extra


def check(name: str, total: int, tests: Callable[[str], list[str]]) -> bool:
    whole = tests("1/1")
    parts = [tests(f"{index}/{total}") for index in range(1, total + 1)]
    found = problems(whole, parts)
    print(f"{name}: {len(whole)} tests, parts {' + '.join(str(len(part)) for part in parts)}")
    for problem in found[:20]:
        print(f"  {problem}")
    return not found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=("backend", "web"))
    parser.add_argument("--total", type=int, required=True)
    args = parser.parse_args()
    if args.suite == "web":
        return 0 if check("web", args.total, web_tests) else 1
    results = [
        check(f"backend, {marker}", args.total, lambda shard, m=marker: backend_tests(m, shard))
        for marker in MARKERS
    ]
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
