# Modified by the Gradus project, 2026.
"""Run memory-heavy, importable functions in short-lived subprocesses.

Unlike ``multiprocessing.spawn``, the fixed ``python -m`` entry point works
from Uvicorn, the CLI, notebooks, ``python -c``, and frozen test runners
without requiring callers to guard their own main module. Arguments and
results travel through private temporary pickle files; callable paths are
fixed by DeepTutor code and are never accepted from an API request.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
import contextlib
import math
import os
from pathlib import Path
import pickle
import shutil
import signal
import stat
import subprocess  # nosec B404 - fixed interpreter/module argv, no shell
import sys
import tempfile
import threading
import time
from typing import Any

from deeptutor.utils.process_limits import DOCUMENT_MEMORY_BYTES, STARTUP_ENVIRONMENT

try:
    import fcntl
except ImportError:  # Windows development hosts
    fcntl = None

DEFAULT_ISOLATED_TIMEOUT_SECONDS = 120.0
_WORKER_MODULE = "deeptutor.runtime.worker_process"
_SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)
#: Processor seconds a child may use beyond its time limit. The kernel applies this one, so it also
#: ends a child whose service was killed and can no longer stop it.
EXTRA_CPU_SECONDS = 5
_DIRECTORY_PREFIX = "deeptutor-worker-"
_LOCK_NAME = ".in-use"
_ABANDONED_AFTER_SECONDS = 60.0
#: Late enough for a directory left just before a restart to be old enough to delete.
_SECOND_CLEANUP_SECONDS = 75.0


def _worker_limit() -> int:
    try:
        return max(1, int(os.environ.get("DEEPTUTOR_ISOLATED_WORKERS", "2") or "2"))
    except ValueError:
        return 2


MAX_CONCURRENT_ISOLATED_WORKERS = _worker_limit()
_WORKER_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_ISOLATED_WORKERS)


class IsolatedWorkerError(RuntimeError):
    """A callable failed inside an isolated worker process."""

    def __init__(
        self,
        message: str,
        *,
        remote_module: str = "",
        remote_type: str = "",
        remote_traceback: str = "",
        remote_attrs: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.remote_module = remote_module
        self.remote_type = remote_type
        self.remote_traceback = remote_traceback
        self.remote_attrs = remote_attrs or {}


class IsolatedWorkerTimeout(TimeoutError):
    """An isolated call exceeded its wall-clock deadline."""


class IsolatedWorkerBusy(IsolatedWorkerTimeout):
    """Other documents used up the time; this one had little or no chance to run."""


class IsolatedWorkerCrashed(IsolatedWorkerError):
    """The child exited without returning a protocol envelope."""


def _write_request(
    path: Path,
    callable_path: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> None:
    path.write_bytes(
        pickle.dumps(
            {"callable_path": callable_path, "args": args, "kwargs": kwargs},
            protocol=pickle.HIGHEST_PROTOCOL,
        )
    )


def _read_envelope(path: Path, callable_path: str, stderr: bytes = b"") -> Any:
    if not path.is_file():
        detail = stderr.decode("utf-8", errors="replace").strip()[-2000:]
        suffix = f": {detail}" if detail else ""
        raise IsolatedWorkerCrashed(
            f"Isolated call {callable_path!r} exited without a result{suffix}"
        )
    try:
        envelope = pickle.loads(path.read_bytes())  # noqa: S301 - private trusted child file
    except Exception as exc:
        raise IsolatedWorkerCrashed(
            f"Isolated call {callable_path!r} returned an invalid result"
        ) from exc
    return _unwrap(envelope, callable_path)


def _unwrap(envelope: object, callable_path: str) -> Any:
    if not isinstance(envelope, dict):
        raise IsolatedWorkerCrashed(f"Isolated call {callable_path!r} returned an invalid envelope")
    if envelope.get("ok") is True:
        return envelope.get("result")
    raise IsolatedWorkerError(
        str(envelope.get("message") or f"Isolated call {callable_path!r} failed"),
        remote_module=str(envelope.get("module") or ""),
        remote_type=str(envelope.get("type") or ""),
        remote_traceback=str(envelope.get("traceback") or ""),
        remote_attrs=(
            dict(envelope.get("attrs")) if isinstance(envelope.get("attrs"), dict) else {}
        ),
    )


def _command(request_path: Path, result_path: Path, memory_bytes: int, timeout: float) -> list[str]:
    paths = [str(request_path), str(result_path)]
    limits = [str(memory_bytes), str(cpu_limit(timeout))]
    return [sys.executable, "-m", _WORKER_MODULE, *paths, *limits]


def cpu_limit(timeout: float, threads: int = 1) -> int:
    """Whole processor seconds for a child that runs up to ``timeout`` seconds on ``threads`` cores.

    The caller stops a slow child by the clock; this limit is for a child whose caller is gone.
    """
    return math.ceil(timeout) * threads + EXTRA_CPU_SECONDS


@contextlib.contextmanager
def worker_directory() -> Iterator[tuple[Path, tuple[int, ...]]]:
    """A private temporary directory, and the descriptors to pass to the child that uses it.

    They hold a lock which lasts until this process and the child are both gone, so
    :func:`remove_abandoned_directories` can tell a directory in use from a leftover.
    """
    with tempfile.TemporaryDirectory(prefix=_DIRECTORY_PREFIX, ignore_cleanup_errors=True) as name:
        if fcntl is None:
            yield Path(name), ()
            return
        lock = os.open(Path(name) / _LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield Path(name), (lock,)
        finally:
            os.close(lock)


def remove_abandoned_directories() -> int:
    """Delete directories left by a service that was killed; return how many.

    Only this user's directories that hold our lock file, which nothing has locked, are deleted.
    """
    if fcntl is None:
        return 0
    removed = 0
    for path in Path(tempfile.gettempdir()).glob(f"{_DIRECTORY_PREFIX}*"):
        try:
            found = path.lstat()
            # A directory this young may belong to a service that has yet to lock it.
            young = time.time() - found.st_mtime < _ABANDONED_AFTER_SECONDS
            if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid() or young:
                continue
            lock = os.open(path / _LOCK_NAME, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(path, ignore_errors=True)
            removed += not path.exists()
        except OSError:
            pass
        finally:
            os.close(lock)
    return removed


async def remove_abandoned_directories_later() -> None:
    """Clean up again after a quick restart, when the first cleanup had to skip young directories."""
    await asyncio.sleep(_SECOND_CLEANUP_SECONDS)
    await asyncio.to_thread(remove_abandoned_directories)


def signal_group(pid: int, number: int) -> bool:
    """Signal a child started in its own session, with its descendants; False if none is left."""
    if os.name != "posix":
        return False
    try:
        os.killpg(pid, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True


@contextlib.asynccontextmanager
async def worker_slot(wait: float | None = None) -> AsyncIterator[None]:
    """Hold one of the places shared by everything that reads documents in this service.

    Raises :class:`IsolatedWorkerBusy` when none is free within ``wait`` seconds.
    """
    started = time.monotonic()
    while not _WORKER_SLOTS.acquire(blocking=False):
        if wait is not None and time.monotonic() - started >= wait:
            raise IsolatedWorkerBusy(f"No document reader was free within {wait:g} seconds")
        await asyncio.sleep(0.02)
    try:
        yield
    finally:
        _WORKER_SLOTS.release()


def run_in_isolated_process_sync(
    callable_path: str,
    *args: Any,
    timeout: float = DEFAULT_ISOLATED_TIMEOUT_SECONDS,
    kwargs: dict[str, Any] | None = None,
    memory_bytes: int = DOCUMENT_MEMORY_BYTES,
) -> Any:
    """Run an importable synchronous callable and block until it exits."""

    if timeout <= 0:
        raise ValueError("timeout must be greater than zero")
    with _WORKER_SLOTS:
        with worker_directory() as (temp_dir, held):
            request_path = temp_dir / "request.pickle"
            result_path = temp_dir / "result.pickle"
            _write_request(request_path, callable_path, tuple(args), dict(kwargs or {}))
            process = subprocess.Popen(  # noqa: S603 - fixed argv and shell=False
                _command(request_path, result_path, memory_bytes, timeout),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                start_new_session=True,
                pass_fds=held,
                env={**os.environ, **STARTUP_ENVIRONMENT},
            )
            try:
                _stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise IsolatedWorkerTimeout(
                    f"Isolated call {callable_path!r} exceeded {timeout:g} seconds"
                ) from exc
            finally:
                _stop_process(process)
            return _read_envelope(result_path, callable_path, stderr)


# A stopped reader may have started a PDF process of its own. Both get SIGTERM, which lets
# multiprocessing's helper release its semaphores, and SIGKILL if anything is left a second later.
_STOP_GRACE_SECONDS = 1.0


def _group_running(pid: int) -> bool:
    """Whether a stopped child's group still has a process that can do anything.

    A helper that outlives the reader is collected by the container's first process, and supervisord
    does so once a second. Until then the group can be signalled although nothing in it runs, and
    every document would wait for that.
    """
    if not signal_group(pid, 0):
        return False
    try:
        processes = [entry for entry in os.listdir("/proc") if entry.isdigit()]
    except OSError:  # No such listing on this system.
        return True
    for entry in processes:
        try:
            stat_line = Path("/proc", entry, "stat").read_text(errors="replace")
        except OSError:  # Ended meanwhile.
            continue
        # The name, in parentheses, may hold anything; state, parent and group follow it.
        state, _parent, group = stat_line.rpartition(")")[2].split()[:3]
        if int(group) == pid and state not in "ZX":
            return True
    # Covers a process started while the list was read; the dead do not mind.
    signal_group(pid, _SIGKILL)
    return False


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    signal_group(process.pid, signal.SIGTERM)
    deadline = time.monotonic() + _STOP_GRACE_SECONDS
    while process.poll() is None or _group_running(process.pid):
        if time.monotonic() >= deadline:
            signal_group(process.pid, _SIGKILL)
            if process.poll() is None:
                process.kill()
            break
        time.sleep(0.01)
    process.communicate()


async def _stop_async_process(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
    signal_group(process.pid, signal.SIGTERM)
    deadline = time.monotonic() + _STOP_GRACE_SECONDS
    while process.returncode is None or _group_running(process.pid):
        if time.monotonic() >= deadline:
            signal_group(process.pid, _SIGKILL)
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            break
        await asyncio.sleep(0.01)
    await process.wait()


async def _stop_to_completion(process: asyncio.subprocess.Process) -> None:
    """Stop the child even if this task is cancelled again; re-raise after."""
    task = asyncio.ensure_future(_stop_async_process(process))
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


async def run_in_isolated_process(
    callable_path: str,
    *args: Any,
    timeout: float = DEFAULT_ISOLATED_TIMEOUT_SECONDS,
    kwargs: dict[str, Any] | None = None,
    memory_bytes: int = DOCUMENT_MEMORY_BYTES,
    wait: float | None = None,
) -> Any:
    """Run a synchronous callable without blocking the caller's event loop.

    Cancelling the coroutine terminates and joins the child before cancellation
    is re-raised, so a disconnected request cannot leave an orphan parser.

    ``timeout`` limits the run alone; ``wait`` limits queueing and running together. If queueing
    took more of ``wait`` than the run was left with, the error is :class:`IsolatedWorkerBusy`.
    """

    if timeout <= 0:
        raise ValueError("timeout must be greater than zero")
    arrived = time.monotonic()
    async with worker_slot(wait):
        queued = time.monotonic() - arrived
        with worker_directory() as (temp_dir, held):
            request_path = temp_dir / "request.pickle"
            result_path = temp_dir / "result.pickle"
            # A batch of attachments may be 100 MB; copying it must not hold the event loop.
            await asyncio.to_thread(
                _write_request, request_path, callable_path, tuple(args), dict(kwargs or {})
            )
            if wait is not None:
                timeout = max(0.01, min(timeout, wait - (time.monotonic() - arrived)))
            process = await asyncio.create_subprocess_exec(
                *_command(request_path, result_path, memory_bytes, timeout),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                pass_fds=held,
                env={**os.environ, **STARTUP_ENVIRONMENT},
            )
            try:
                _stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
            except asyncio.TimeoutError as exc:
                if queued > timeout:
                    raise IsolatedWorkerBusy(
                        f"Isolated call {callable_path!r} queued for {queued:.0f} seconds"
                    ) from exc
                raise IsolatedWorkerTimeout(
                    f"Isolated call {callable_path!r} exceeded {timeout:g} seconds"
                ) from exc
            finally:
                await _stop_to_completion(process)
            return await asyncio.to_thread(_read_envelope, result_path, callable_path, stderr)


__all__ = [
    "DEFAULT_ISOLATED_TIMEOUT_SECONDS",
    "IsolatedWorkerBusy",
    "IsolatedWorkerCrashed",
    "IsolatedWorkerError",
    "IsolatedWorkerTimeout",
    "MAX_CONCURRENT_ISOLATED_WORKERS",
    "cpu_limit",
    "remove_abandoned_directories",
    "remove_abandoned_directories_later",
    "run_in_isolated_process",
    "run_in_isolated_process_sync",
    "signal_group",
    "worker_directory",
    "worker_slot",
]
