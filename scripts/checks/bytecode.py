#!/usr/bin/env python
# MIT-licensed project file (not derived from DeepTutor sources).
"""Fail when a module would be compiled again in every process that loads it.

The image forbids writing bytecode at run time. Each document is read in a process of its own, so
without bytecode from the build every file costs a second or more before its reading starts.

Usage: ``python scripts/checks/bytecode.py MODULE...``
"""

from __future__ import annotations

import importlib
from pathlib import Path
import sys


def without_bytecode() -> list[str]:
    """Source files of the loaded modules whose bytecode is missing or older than they are."""
    missing = []
    for module in list(sys.modules.values()):
        spec = getattr(module, "__spec__", None)
        if spec is None or not spec.has_location or not str(spec.origin).endswith(".py"):
            continue
        source = Path(spec.origin)
        try:
            header = Path(spec.cached or "").read_bytes()[:16]
            fresh = int.from_bytes(header[8:12], "little") == int(source.stat().st_mtime)
        except OSError:
            fresh = False
        if not fresh:
            missing.append(str(source))
    return sorted(missing)


def main(names: list[str]) -> int:
    # The script itself is no module of the application.
    sys.modules.pop("__main__", None)
    for name in names:
        importlib.import_module(name)
    missing = without_bytecode()
    if missing:
        print(f"{len(missing)} loaded modules have no usable bytecode:", *missing[:20], sep="\n")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
