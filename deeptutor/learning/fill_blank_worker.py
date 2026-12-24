"""Resident worker process for ``fill_blank`` equivalence tasks.

Started by ``fill_blank._Worker`` as ``python -I fill_blank_worker.py <fill_blank.py> <memory_bytes>``. It loads the
standard-library-only ``fill_blank.py`` by path, imports sympy once, then answers one JSON task per input line with
one JSON line on the original stdout. The parent enforces the wall-clock budget by SIGKILL; this process adds an
address-space cap (current size + ``memory_bytes``) and a per-task CPU limit. It exits when stdin closes.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib.util
import json
import os
import random
import resource
import sys


def _vm_size() -> int:
    try:
        with open("/proc/self/statm") as handle:
            return int(handle.read().split()[0]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        return 0


def _cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


def main() -> int:
    path, memory = sys.argv[1], int(sys.argv[2])
    out_fd = os.dup(1)
    os.dup2(2, 1)  # stray prints can never corrupt the protocol channel
    spec = importlib.util.spec_from_file_location("_fill_blank_resident", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["_fill_blank_resident"] = module
    spec.loader.exec_module(module)
    try:
        import sympy  # noqa: F401
        import sympy.parsing.sympy_parser  # noqa: F401
    except ImportError:
        pass
    limit = _vm_size() + memory
    try:
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    except (ValueError, OSError):
        pass

    def reply(value) -> None:
        data = json.dumps(value).encode() + b"\n"
        while data:
            data = data[os.write(out_fd, data) :]

    reply_ready = b"ready\n"
    os.write(out_fd, reply_ready)
    for line in sys.stdin.buffer:
        try:
            # CPU is cumulative per process: allow this task three more seconds on top of what is used.
            resource.setrlimit(
                resource.RLIMIT_CPU, (int(_cpu_seconds()) + 3, resource.RLIM_INFINITY)
            )
        except (ValueError, OSError):
            pass
        try:
            # Fixed seeds: sympy's numeric probes in ``Expr.equals`` must not depend on the worker's history,
            # or the same input would give different fallback reasons.
            random.seed(0)
            try:
                import sympy.core.random as sympy_random

                sympy_random.seed(0)
            except Exception:
                pass
            task = json.loads(line)
            prepared_answer = module._prepare(task["answer"])
            prepared = [module._prepare(text) for text in task["standards"]]
            result = module._compute(prepared, prepared_answer)
        except BaseException:
            result = None
        reply(list(result) if result is not None else None)
        if result is None:
            return 1  # state may be damaged (MemoryError and the like); the parent replaces this worker
    return 0


if __name__ == "__main__":
    sys.exit(main())
