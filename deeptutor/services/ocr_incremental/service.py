"""Process-wide incremental queue and its in-process ticker (no resident process).

The queue directory is application-level (the admin/system path service), never the
per-request user scope.  With several workers every worker may enqueue, but only the
process holding the non-blocking ``ticker.lock`` dispatches; the others keep trying to
become leader so a dead leader is replaced.

The leader also runs page retries and an hourly stray-file cleanup.  Shutdown
sets a stop flag, waits up to ``STOP_TIMEOUT_S`` for the in-flight tick (the runner
returns unfinished rows to ``queued`` without spending an attempt, and the Modal subprocess
is killed) and then cancels the ticker.  Credential expiry is checked at start-up and
then hourly; the registry logs at most one WARNING per credential per UTC day.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextvars import copy_context
import fcntl
import functools
import logging
import os
from pathlib import Path
import threading

from .clock import SystemClock
from .queue import IncrementalQueue, QueuedFile

logger = logging.getLogger(__name__)

NOT_CONFIGURED = (
    "no incremental OCR batch runner is configured"
)
POLL_S = 5.0
STOP_TIMEOUT_S = 30.0
CLEANUP_EVERY_S = 3600.0
CREDENTIALS_EVERY_S = 3600.0
RETRIES_EVERY_S = 60.0


class UnconfiguredRunner:
    """Placeholder until the engine chain lands: every file is reported, none is lost."""

    def __init__(self, reason: str = NOT_CONFIGURED) -> None:
        self.reason = reason

    def run_batch(self, files: list[QueuedFile]) -> dict[str, str | None]:
        return {f.file_id: self.reason for f in files}


_lock = threading.Lock()
_queue: IncrementalQueue | None = None
_state_dir: Path | None = None
_runner: object = UnconfiguredRunner()
_ticker: asyncio.Task | None = None
_leader_fd: int | None = None
_stop = threading.Event()
_inflight: asyncio.Future | None = None
_review = None
_ledger = None
_deleted_materials = None
_credentials = None
_credentials_task: asyncio.Task | None = None
_bib_task: asyncio.Task | None = None
_bib_inflight: asyncio.Future | None = None


def default_state_dir() -> Path:
    """Application-level queue directory, resolved once from the admin path service."""
    global _state_dir
    with _lock:
        if _state_dir is None:
            from deeptutor.multi_user.paths import get_admin_path_service

            path = get_admin_path_service().get_runtime_state_dir() / "ocr_incremental"
            path.mkdir(parents=True, exist_ok=True)
            _state_dir = path
        return _state_dir


class _RunnerProxy:
    def run_batch(self, files: list[QueuedFile]) -> dict[str, str | None]:
        return _runner.run_batch(files)  # type: ignore[attr-defined]

    def pop_details(self) -> dict[str, dict]:
        pop = getattr(_runner, "pop_details", None)
        return pop() if callable(pop) else {}


def set_batch_runner(runner: object) -> None:
    """Install the batch runner (the engine chain is wired here)."""
    global _runner
    _runner = runner


def get_batch_runner() -> object:
    return _runner


def stop_requested() -> bool:
    return _stop.is_set()


def get_queue() -> IncrementalQueue:
    global _queue
    from .config import small_file_max_pages

    state_dir = default_state_dir()
    with _lock:
        if _queue is None:
            _queue = IncrementalQueue(
                state_dir,
                clock=SystemClock(),
                runner=_RunnerProxy(),
                small_max_pages=small_file_max_pages(),
            )
        return _queue


def get_review_store():
    """Application-level review store (``<state_dir>/review.json``)."""
    global _review
    state_dir = default_state_dir()
    with _lock:
        if _review is None:
            from .review import ReviewStore

            _review = ReviewStore(state_dir / "review.json", clock=SystemClock())
        return _review


def _state_file_exists(name: str) -> bool:
    from deeptutor.multi_user.paths import get_admin_path_service

    return (get_admin_path_service().get_runtime_state_dir() / "ocr_incremental" / name).is_file()


def drop_review_kb(key: str) -> int:
    """Forget a deleted KB's review entries; touches nothing when no review store exists yet."""
    if _review is None and not _state_file_exists("review.json"):
        return 0
    return get_review_store().drop_kb(key)


def drop_queue_kb(key: str) -> int:
    """Forget a deleted KB's queue rows (running rows are cancelled); no-op without a queue file."""
    if _queue is None and not _state_file_exists("queue.json"):
        return 0
    return get_queue().drop_kb(key)


def forget_libraries_gone_from(folders: Sequence[Path]) -> int:
    """Forget the libraries that were removed together with the folders they lay in.

    The hourly cleanup leaves their records alone: a folder that is gone altogether may also be a
    disk that is not mounted. Returns how many rows went.
    """
    if _queue is None and not _state_file_exists("queue.json"):
        return 0
    gone = {
        row.kb_name
        for row in get_queue().list_files()
        if row.base_dir
        and any(Path(row.base_dir).is_relative_to(folder) for folder in folders)
        and not (Path(row.base_dir) / (row.kb_ref or row.kb_name)).exists()
    }
    for key in gone:
        drop_review_kb(key)
    return sum(drop_queue_kb(key) for key in gone)


def get_deleted_material_cleanup():
    """The one :class:`DeletedMaterialCleanup` of this process."""
    global _deleted_materials
    queue, review, state_dir = get_queue(), get_review_store(), default_state_dir()
    with _lock:
        if _deleted_materials is None:
            from .deleted_materials import DeletedMaterialCleanup

            _deleted_materials = DeletedMaterialCleanup(
                queue, review, state_dir / "work", _all_library_dirs, SystemClock().now
            )
        return _deleted_materials


def preview_deleted_materials():
    """The :class:`DeletedMaterials` the next cleanup would remove. Creates and changes nothing."""
    from deeptutor.multi_user.paths import get_admin_path_service

    from .deleted_materials import DeletedMaterialCleanup
    from .queue import SavedQueue
    from .review import ReviewStore

    # Not default_state_dir(), which creates the directory.
    state_dir = get_admin_path_service().get_runtime_state_dir() / "ocr_incremental"
    return DeletedMaterialCleanup(
        SavedQueue(state_dir),
        ReviewStore(state_dir / "review.json", clock=SystemClock()),
        state_dir / "work",
        _all_library_dirs,
        SystemClock().now,
    ).find()


def _all_library_dirs() -> dict[Path, str]:
    from deeptutor.services.rag.student_storage import library_directories

    return library_directories()


def forget_deleted_materials(key: str) -> list[str]:
    """Remove the OCR records of documents just deleted from the library ``key``. Blocks on the disk."""
    if _queue is None and not _state_file_exists("queue.json"):
        return []
    return get_deleted_material_cleanup().run(key)


def get_spend_ledger():
    """Application-level spend ledger (``<state_dir>/spend.json``)."""
    global _ledger
    state_dir = default_state_dir()
    with _lock:
        if _ledger is None:
            from .spend import SpendLedger

            _ledger = SpendLedger(state_dir / "spend.json", clock=SystemClock())
        return _ledger


def get_credential_registry():
    """Credential registry at ``<settings_dir>/ocr_credentials.json`` (names and dates only)."""
    global _credentials
    with _lock:
        if _credentials is None:
            from .credentials import CredentialRegistry, default_path

            _credentials = CredentialRegistry(default_path(), clock=SystemClock())
        return _credentials


def install_default_runner() -> bool:
    """Build the production runner from the settings; keep the placeholder when unconfigured."""
    from .config import build_production_runner

    runner, message = build_production_runner(
        default_state_dir(),
        review=get_review_store(),
        ledger=get_spend_ledger(),
        credentials=get_credential_registry(),
        stop=stop_requested,
        cancelled=lambda file_id: get_queue().is_cancelled(file_id),
    )
    if runner is None:
        logger.warning("ocr_incremental: runner not installed: %s", message)
        set_batch_runner(UnconfiguredRunner(f"incremental OCR is not configured: {message}"))
        return False
    logger.info("ocr_incremental: runner installed: %s", message)
    set_batch_runner(runner)
    try:
        runner.sweep_swaps()  # an interrupted retry swap is repaired before any batch runs
    except Exception:
        logger.exception("incremental OCR swap sweep failed")
    adopt_configured_dirs(runner)
    return True


def adopt_configured_dirs(runner: object) -> list[str]:
    """Adopt the complete paid books of the settings' ``adopt_dirs`` (start-up)."""
    dirs = tuple(getattr(runner, "adopt_dirs", ()) or ())
    work_root = getattr(runner, "work_root", None)
    adopted: list[str] = []
    if not dirs or work_root is None:
        return adopted
    from .adopt import adopt_books

    for directory in dirs:
        try:
            got = adopt_books(Path(directory), work_root=Path(work_root))
        except Exception:  # noqa: BLE001 - a bad directory never stops the start-up
            logger.exception("ocr_incremental: adoption from %s failed", directory)
            continue
        adopted += got
        logger.info("ocr_incremental: adopted %d book(s) from %s", len(got), directory)
    return adopted


def reset_for_tests() -> None:
    global _queue, _runner, _ticker, _state_dir, _leader_fd, _review, _ledger, _credentials
    global _inflight, _credentials_task, _bib_task, _bib_inflight, _deleted_materials
    with _lock:
        _deleted_materials = None
        _bib_task = None
        _bib_inflight = None
        _queue = None
        _runner = UnconfiguredRunner()
        _ticker = None
        _state_dir = None
        _review = None
        _ledger = None
        _credentials = None
        _inflight = None
        _credentials_task = None
        _stop.clear()
        if _leader_fd is not None:
            os.close(_leader_fd)
            _leader_fd = None


def try_become_leader(state_dir: Path) -> bool:
    """Take the non-blocking ticker lock; it is held for the process lifetime."""
    global _leader_fd
    if _leader_fd is not None:
        return True
    fd = os.open(Path(state_dir) / "ticker.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _leader_fd = fd
    logger.info("ocr_incremental: leader: this process (pid %d) is the ticker leader", os.getpid())
    return True


def _run_bib_retries() -> None:
    """One bounded bib retry round over the pending index (the only place that uses the
    network).  Runs on the bib task's own worker thread, never inside the OCR tick."""
    state_dir = _state_dir
    if state_dir is None:
        return
    try:
        from .config import run_bib_retries

        outcomes = run_bib_retries(state_dir, stop=stop_requested)
    except Exception:  # never disturbs the ticker
        logger.exception("incremental OCR bib retry round failed")
        return
    done = sum(1 for o in outcomes if o == "final")
    if done:
        logger.info("incremental OCR bib: %d record(s) completed", done)


async def _bib_loop() -> None:
    """Own timer of the bib retries (every ``RETRIES_EVERY_S``), apart from the OCR tick loop: a slow
    network round never delays a batch dispatch.  Only the ticker leader runs it."""
    global _bib_inflight
    while not _stop.is_set():
        try:
            state_dir = _state_dir
            if state_dir is not None and try_become_leader(state_dir):
                future = asyncio.get_running_loop().run_in_executor(
                    None, copy_context().run, _run_bib_retries
                )
                _bib_inflight = future
                try:
                    await asyncio.shield(future)
                finally:
                    if _bib_inflight is future and future.done():
                        _bib_inflight = None
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("incremental OCR bib timer failed")
        await asyncio.sleep(RETRIES_EVERY_S)


def _run_retries() -> None:
    runner = _runner
    run_retries = getattr(runner, "run_retries", None)
    review = getattr(runner, "review", None)
    if not callable(run_retries) or review is None or not review.pending_retries():
        return
    outcome = run_retries()
    for file_id, error in outcome.items():
        if error:
            logger.warning("OCR page retry of %s: %s", file_id, error)


async def _in_executor(func) -> object:
    """Run ``func`` on a worker thread; the future is kept so shutdown can wait for it."""
    global _inflight
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, copy_context().run, func)
    _inflight = future
    try:
        return await asyncio.shield(future)
    finally:
        if _inflight is future and future.done():
            _inflight = None


def _cleanup(queue: IncrementalQueue) -> list[str]:
    from deeptutor.services.rag.student_storage import StorageUnreadable

    removed = list(queue.cleanup_strays())
    sweep = getattr(_runner, "sweep_swaps", None)
    if callable(sweep):
        removed += sweep()  # interrupted retry swaps: restore or remove
    cleanup_work = getattr(_runner, "cleanup_work", None)
    if callable(cleanup_work):
        # .work dirs kept after a failure, older than 24 h (complete unadopted paid books: 7 days)
        removed += cleanup_work()
    try:
        deleted = get_deleted_material_cleanup().run()
    except StorageUnreadable as exc:
        # The message says where; a traceback would print paths with names students chose.
        logger.error("OCR results of deleted materials were not cleaned: %s", exc)
    except Exception:  # one unreadable library must not stop the other cleanups
        logger.exception("OCR records of deleted materials were not cleaned")
    else:
        if deleted:
            logger.info("Removed %d OCR record(s) of deleted materials", len(deleted))
        removed += deleted
    return removed


async def _tick_loop(queue: IncrementalQueue) -> None:
    clock = SystemClock()
    last_cleanup = 0.0
    last_retries = 0.0
    while not _stop.is_set():
        try:
            if not try_become_leader(queue.state_dir):
                await asyncio.sleep(POLL_S)
                continue
            if clock.now() - last_cleanup >= CLEANUP_EVERY_S:
                last_cleanup = clock.now()
                removed = await _in_executor(functools.partial(_cleanup, queue))
                if removed:
                    logger.info("incremental OCR cleanup removed %d stray file(s)", len(removed))
            await _in_executor(queue.recover)
            due = await _in_executor(queue.next_due_at)
            if due is None or clock.now() - last_retries >= RETRIES_EVERY_S:
                # Retries run at least every RETRIES_EVERY_S, even while batches are due
                last_retries = clock.now()
                await _in_executor(_run_retries)
            if due is None:
                await asyncio.sleep(POLL_S)
                continue
            delay = due - clock.now()
            if delay > 0:
                await asyncio.sleep(min(delay, POLL_S) + 0.05)
                continue
            await _in_executor(functools.partial(queue.tick, stop=stop_requested))
        except asyncio.CancelledError:
            raise
        except Exception:  # keep the ticker alive; the queue records per-file errors
            logger.exception("incremental OCR tick failed")
            await asyncio.sleep(POLL_S)


def ensure_ticker() -> None:
    """Start the in-process ticker on the running loop (idempotent)."""
    global _ticker, _bib_task
    if _ticker is not None and not _ticker.done():
        return
    if _stop.is_set() and any(f is not None and not f.done() for f in (_inflight, _bib_inflight)):
        # Work from before a stop is still running; clearing the flag would let it go on
        logger.warning(
            "incremental OCR ticker not restarted: work from before the stop is still running"
        )
        return
    loop = asyncio.get_running_loop()
    _stop.clear()
    from .steps import bind_event_loop

    bind_event_loop(loop)
    _ticker = loop.create_task(_tick_loop(get_queue()))
    if _bib_task is None or _bib_task.done():
        _bib_task = loop.create_task(_bib_loop())  # Its own timer, apart from the tick


async def stop_ticker(timeout_s: float = STOP_TIMEOUT_S) -> None:
    """Signal the runner, wait (bounded) for the in-flight work, then cancel the ticker."""
    global _ticker, _bib_task
    _stop.set()
    bib_task, _bib_task = _bib_task, None
    if bib_task is not None and not bib_task.done():
        bib_task.cancel()  # the timer only; a running round stops between entries (stop flag)
        try:
            await bib_task
        except asyncio.CancelledError:
            pass
    waiting = {f for f in (_inflight, _bib_inflight) if f is not None and not f.done()}
    if waiting:
        _done, pending = await asyncio.wait(waiting, timeout=timeout_s)
        if pending:
            logger.warning(
                "incremental OCR work still running after %.0f s at shutdown; its rows are "
                "recovered on the next start",
                timeout_s,
            )
    task, _ticker = _ticker, None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    from .steps import bind_event_loop

    bind_event_loop(None)
    if _bib_inflight is None or _bib_inflight.done():  # Close the cached lookup connections
        try:
            from .config import close_bib_caches

            close_bib_caches()
        except Exception:
            logger.debug("closing the bib lookup caches failed", exc_info=True)


async def _credentials_loop() -> None:
    while True:
        try:
            registry = get_credential_registry()
            await asyncio.to_thread(registry.daily_check)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("OCR credential check failed")
        await asyncio.sleep(CREDENTIALS_EVERY_S)


def ensure_credentials_timer() -> None:
    """Check at start-up, then hourly (the registry logs once per credential per day)."""
    global _credentials_task
    if _credentials_task is not None and not _credentials_task.done():
        return
    _credentials_task = asyncio.get_running_loop().create_task(_credentials_loop())


async def stop_credentials_timer() -> None:
    global _credentials_task
    task, _credentials_task = _credentials_task, None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
