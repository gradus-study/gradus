"""One PDFium call at a time per spawned interpreter.

Timeouts include pool startup, queueing and one retry after another caller resets
the pool. This bounds caller latency even when all workers are saturated.
"""

from __future__ import annotations

import asyncio
import atexit
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
import multiprocessing
import os
import threading
from time import monotonic
from typing import TypeVar

from deeptutor.utils.process_limits import (
    PDF_POOL_MEMORY_BYTES,
    STARTUP_ENVIRONMENT,
    limit_own_memory,
)

from . import _worker

DEFAULT_TIMEOUT = 60.0
_SHUTDOWN_TIMEOUT = 5.0
_KILL_TIMEOUT = 1.0
_Result = TypeVar("_Result")
_lock = threading.Lock()
# Spawned workers, including later replacements, copy this process's environment; it cannot be
# given to the pool. Set on import because changing it beside running threads is not safe.
os.environ.update(STARTUP_ENVIRONMENT)
_pool: ProcessPoolExecutor | None = None


def _submit(
    operation: Callable[..., _Result], *args
) -> tuple[ProcessPoolExecutor, Future[_Result]]:
    global _pool
    with _lock:
        if _pool is None:
            _pool = ProcessPoolExecutor(
                max_workers=int(os.environ.get("PDF_BACKEND_WORKERS", "2")),
                mp_context=multiprocessing.get_context("spawn"),
                max_tasks_per_child=500,
                initializer=limit_own_memory,
                initargs=(PDF_POOL_MEMORY_BYTES,),
            )
        pool = _pool
        try:
            return pool, pool.submit(_worker.execute, operation, *args)
        except BrokenProcessPool as exc:
            _pool = None
            pool.shutdown(wait=False, cancel_futures=True)
            raise RuntimeError("PDF worker pool failed during submission; pool reset") from exc


def _reset(pool: ProcessPoolExecutor) -> None:
    """Discard only the failed generation, including workers stuck in native code."""
    global _pool
    with _lock:
        if pool is not _pool:
            return
        _pool = None
    _stop(pool, grace=0)


def _stop(pool: ProcessPoolExecutor, *, grace: float) -> None:
    # Capture handles before shutdown clears the executor's process mapping.
    workers = (getattr(pool, "_processes", None) or {}).copy()
    manager = getattr(pool, "_executor_manager_thread", None)
    pool.shutdown(wait=False, cancel_futures=True)
    deadline = monotonic() + grace
    for process in workers.values():
        process.join(timeout=max(0, deadline - monotonic()))
    for process in workers.values():
        if process.is_alive():
            process.kill()
    deadline = monotonic() + _KILL_TIMEOUT
    for process in workers.values():
        process.join(timeout=max(0, deadline - monotonic()))
    # The manager also reaps workers; let it finish publishing their exit codes.
    if manager is not None:
        manager.join(timeout=max(0, deadline - monotonic()))


def _was_reset(pool: ProcessPoolExecutor) -> bool:
    with _lock:
        return pool is not _pool


def call(operation: Callable[..., _Result], *args, timeout: float) -> _Result:
    deadline = monotonic() + timeout
    for attempt in range(2):
        pool, future = _submit(operation, *args)
        try:
            return future.result(timeout=max(0, deadline - monotonic()))
        except TimeoutError as exc:
            _reset(pool)
            raise TimeoutError(
                f"PDF {operation.__name__} timed out after {timeout}s; pool reset"
            ) from exc
        except BrokenProcessPool as exc:
            if attempt == 0 and _was_reset(pool) and monotonic() < deadline:
                continue
            _reset(pool)
            raise RuntimeError(
                f"PDF worker crashed during {operation.__name__}; pool reset"
            ) from exc


async def acall(operation: Callable[..., _Result], *args, timeout: float) -> _Result:
    deadline = monotonic() + timeout
    for attempt in range(2):
        pool, future = _submit(operation, *args)
        wrapped = asyncio.wrap_future(future)
        try:
            done, _ = await asyncio.wait({wrapped}, timeout=max(0, deadline - monotonic()))
            if not done:
                wrapped.cancel()
                raise TimeoutError
            return wrapped.result()
        except TimeoutError as exc:
            await asyncio.to_thread(_reset, pool)
            raise TimeoutError(
                f"PDF {operation.__name__} timed out after {timeout}s; pool reset"
            ) from exc
        except BrokenProcessPool as exc:
            if attempt == 0 and _was_reset(pool) and monotonic() < deadline:
                continue
            await asyncio.to_thread(_reset, pool)
            raise RuntimeError(
                f"PDF worker crashed during {operation.__name__}; pool reset"
            ) from exc


def shutdown() -> None:
    global _pool
    with _lock:
        pool, _pool = _pool, None
    if pool is not None:
        _stop(pool, grace=_SHUTDOWN_TIMEOUT)


# Run before concurrent.futures' interpreter-exit joins, which can otherwise
# wait forever for native code. The callback always sees the latest generation.
# threading._register_atexit is private (concurrent.futures uses it too) and refuses
# registration once interpreter shutdown has begun; fall back to atexit then.
try:
    threading._register_atexit(shutdown)
except RuntimeError:
    atexit.register(shutdown)
