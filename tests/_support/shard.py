"""Run one part of the backend suite: ``-p tests._support.shard --shard 2/4``.

Whole files are dealt out, so shared fixtures stay together and a part never imports the files of
the others. File size stands in for running time, which nobody has to record or keep up to date.
Every process computes the same parts from the same checkout, so they need no coordination.
"""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

import pytest


def parse_shard(value: str) -> tuple[int, int]:
    """Read ``INDEX/TOTAL``, where INDEX counts from 1."""
    index, _, total = value.partition("/")
    if not (index.isdecimal() and total.isdecimal() and 1 <= int(index) <= int(total)):
        raise ValueError(f"--shard must be INDEX/TOTAL with 1 <= INDEX <= TOTAL, got {value!r}")
    return int(index), int(total)


def split(sizes: dict[str, int], total: int) -> list[set[str]]:
    """Deal files into parts of similar size; each file lands in exactly one part."""
    parts: list[set[str]] = [set() for _ in range(total)]
    loads = [0] * total
    for name in sorted(sizes, key=lambda name: (-sizes[name], name)):
        lightest = loads.index(min(loads))
        parts[lightest].add(name)
        loads[lightest] += sizes[name]
    return parts


def _is_test_file(path: Path, patterns: Iterable[str]) -> bool:
    return any(fnmatchcase(path.name, pattern) for pattern in patterns)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--shard", default="1/1", help="run part INDEX of TOTAL, e.g. 2/4")


class _Shard:
    """Skip the test files that belong to the other parts."""

    def __init__(self, config: pytest.Config, index: int, total: int) -> None:
        self._patterns = config.getini("python_files")
        base = config.invocation_params.dir
        sizes: dict[str, int] = {}
        for argument in config.args:
            root = (base / argument.split("::", 1)[0]).resolve()
            for path in [root] if root.is_file() else root.rglob("*.py"):
                if _is_test_file(path, self._patterns):
                    sizes[str(path)] = path.stat().st_size
        self._known = set(sizes)
        self._mine = split(sizes, total)[index - 1]

    def pytest_ignore_collect(self, collection_path: Path) -> bool | None:
        if not _is_test_file(collection_path, self._patterns) or collection_path.is_dir():
            return None
        name = str(collection_path.resolve())
        if name not in self._known:
            # Guessing here would run the file in every part or in none.
            raise pytest.UsageError(f"--shard: {collection_path} is in no part")
        return None if name in self._mine else True


def pytest_configure(config: pytest.Config) -> None:
    try:
        index, total = parse_shard(config.getoption("--shard"))
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from None
    if total > 1:
        config.pluginmanager.register(_Shard(config, index, total), "shard")
