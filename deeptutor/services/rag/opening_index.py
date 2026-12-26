# MIT-licensed project file (not derived from DeepTutor sources).
"""Keeps, for each large PDF of a library, the bytes that make it quick to open.

What they are is described in :mod:`deeptutor.utils.pdf_backend.opening_index`. They lie in the
folder of the library, apart from the file, which never changes. They can be deleted at any time:
the reader then opens the file as it is, and they are built again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
import contextlib
from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import tempfile
import time

from deeptutor.runtime.isolated_worker import (
    IsolatedWorkerError,
    IsolatedWorkerTimeout,
    run_in_isolated_process,
)

logger = logging.getLogger(__name__)

#: A smaller file arrives whole within a second or so, whatever its page tree is like. Above this
#: every PDF gains: one with all pages under one node takes a request per page to open, and one in
#: neat groups still takes some twenty, each waiting for the one before.
SMALLEST_FILE_BYTES = 1024 * 1024
#: How long opening a book waits for them. The reader gives up asking after five seconds.
OPENING_WAIT_SECONDS = 2.5
BUILD_TIMEOUT_SECONDS = 60.0
#: Counts the changes in what is built from the same file; a new number makes all kept ones void.
FORMAT = 1
_FOLDER = ".opening"
_BUILD = "deeptutor.utils.pdf_backend.opening_index:build"


@dataclass(frozen=True)
class IndexedPdf:
    """A PDF and what a viewer reads after it, as if both were one file."""

    original: Path
    original_size: int
    tail: Path
    tail_size: int
    #: Changes with the original.
    version: str

    @property
    def size(self) -> int:
        return self.original_size + self.tail_size


def _version(path: Path) -> tuple[str, int]:
    """What tells this content of the file from an earlier one, and its size."""
    found = path.stat()
    facts = f"{FORMAT}:{found.st_size}:{found.st_mtime_ns}"
    return hashlib.sha256(facts.encode()).hexdigest()[:16], found.st_size


def is_unchanged(pdf: IndexedPdf) -> bool:
    return _version(pdf.original)[0] == pdf.version


def _key(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()[:32]


def _name(kb_dir: Path, path: Path) -> str:
    return path.relative_to((kb_dir / "raw").resolve()).as_posix()


def _is_pdf(path: Path) -> bool:
    return path.suffix.lower() == ".pdf"


def find(kb_dir: Path, path: Path) -> IndexedPdf | None:
    """The index that fits the file as it is now. ``path`` is resolved, below ``raw/``."""
    version, size = _version(path)
    tail = kb_dir / _FOLDER / f"{_key(_name(kb_dir, path))}.{version}.tail"
    try:
        return IndexedPdf(path, size, tail, tail.stat().st_size, version)
    except FileNotFoundError:
        return None


def forget(kb_dir: Path, name: str) -> None:
    """Delete what is kept for a file that is gone; ``name`` is its path below ``raw/``."""
    for kept in (kb_dir / _FOLDER).glob(f"{_key(name)}.*"):
        kept.unlink(missing_ok=True)


def _wanted(kb_dir: Path, path: Path) -> Path | None:
    """Where the index of this file goes, unless it needs none, has one or cannot have one."""
    version, size = _version(path)
    if not _is_pdf(path) or size < SMALLEST_FILE_BYTES:
        return None
    tail = kb_dir / _FOLDER / f"{_key(_name(kb_dir, path))}.{version}.tail"
    return None if tail.exists() or tail.with_suffix(".refused").exists() else tail


def _store(path: Path, target: Path, content: bytes) -> None:
    """Write ``target`` in one step, and only while the file it was built from is still there."""
    version = target.name.split(".")[1]
    if _version(path)[0] != version:
        return
    # Not its parents: a library that was deleted meanwhile must not come back.
    target.parent.mkdir(exist_ok=True)
    staged: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".new-", delete=False) as file:
            staged = Path(file.name)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(staged, target)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    for other in target.parent.glob(f"{target.name.split('.')[0]}.*"):
        if other != target:
            other.unlink(missing_ok=True)
    # The file may have been replaced or deleted while this was written.
    try:
        is_current = _version(path)[0] == version
    except FileNotFoundError:
        is_current = False
    if not is_current:
        target.unlink(missing_ok=True)


def _look_through(kb_dir: Path) -> list[Path]:
    """Delete what belongs to no file of the library any more; return the files without an index."""
    started = time.time()
    raw = (kb_dir / "raw").resolve()
    current: set[str] = set()
    missing: list[Path] = []
    for path in sorted(raw.rglob("*")):
        with contextlib.suppress(OSError, ValueError):
            path = path.resolve()
            if not _is_pdf(path) or not path.is_file():
                continue
            current.add(f"{_key(_name(kb_dir, path))}.{_version(path)[0]}")
            if _wanted(kb_dir, path) is not None:
                missing.append(path)
    for kept in (kb_dir / _FOLDER).glob("*"):
        with contextlib.suppress(OSError):
            # A younger one may belong to a file that came after the look at `raw/`.
            if kept.stem not in current and kept.stat().st_mtime < started:
                kept.unlink()
    return missing


class OpeningIndexes:
    """Builds them, one at a time, each file once however many people open it.

    With several server processes two of them may build the same one; the result is the same.
    """

    SWEEP_DELAY_SECONDS = 60.0
    #: Between two books of the sweep, so that it never keeps the disk or a processor busy.
    SWEEP_PAUSE_SECONDS = 1.0

    def __init__(self) -> None:
        self._building: dict[Path, asyncio.Task[None]] = {}
        #: Stopped by a limit. Trying again soon would end the same way, so only a restart does.
        self._stopped: set[Path] = set()
        self._one_at_a_time = asyncio.Semaphore(1)
        self._sweep: asyncio.Task[None] | None = None
        self._listens = False
        self._added: set[asyncio.Task[None]] = set()
        #: Held for all files that came in, so that a reader waits for one of them at most.
        self._adding = asyncio.Lock()

    @classmethod
    def of(cls, app: object) -> OpeningIndexes:
        """The one of this server process."""
        state = app.state  # type: ignore[attr-defined]
        if not isinstance(getattr(state, "opening_indexes", None), cls):
            state.opening_indexes = cls()
        return state.opening_indexes

    def listen(self) -> None:
        """From now on build for the files that :func:`files_added` names."""
        global _listening
        self._listens = True
        _listening = (self, asyncio.get_running_loop())

    def _begin(self, kb_dir: Path, paths: list[Path]) -> None:
        if not self._listens:  # Stopped since the files were named.
            return
        task = asyncio.create_task(self._prepare_added(kb_dir, paths))
        self._added.add(task)
        task.add_done_callback(self._added.discard)

    async def _prepare_added(self, kb_dir: Path, paths: list[Path]) -> None:
        async with self._adding:
            for path in paths:
                await self.prepare(kb_dir, path)

    async def prepare(self, kb_dir: Path, path: Path, *, wait: float | None = None) -> None:
        """Build the index of ``path`` if it needs one.

        Returns after ``wait`` seconds at the latest; the work then goes on for the next reader.
        Never fails: without an index the file is read as it is.
        """
        try:
            target = await asyncio.to_thread(_wanted, kb_dir, path)
        except OSError:
            return
        if target is None or target in self._stopped:
            return
        task = self._building.get(target)
        if task is None:
            task = self._building[target] = asyncio.create_task(self._build(kb_dir, path, target))
            task.add_done_callback(lambda _task: self._building.pop(target, None))
        await asyncio.wait({task}, timeout=wait)

    async def _build(self, kb_dir: Path, path: Path, target: Path) -> None:
        shown = f"'{_name(kb_dir, path)}' in '{kb_dir.name}'"
        try:
            async with self._one_at_a_time:
                tail, reason = await run_in_isolated_process(
                    _BUILD, str(path), timeout=BUILD_TIMEOUT_SECONDS
                )
            if not tail:
                logger.info("No opening index for %s: %s", shown, reason)
                target = target.with_suffix(".refused")
            await asyncio.to_thread(_store, path, target, tail or reason.encode())
        except FileNotFoundError:
            pass  # Deleted meanwhile.
        except (IsolatedWorkerError, IsolatedWorkerTimeout, OSError) as error:
            if getattr(error, "remote_type", "") == "FileNotFoundError":
                return  # Deleted meanwhile, as the limited process saw it.
            self._stopped.add(target)
            logger.warning("The opening index for %s could not be built: %s", shown, error)

    async def start_sweep(self) -> None:
        """Soon, build what is missing in all libraries. For one server process only."""
        if self._sweep is None or self._sweep.done():
            self._sweep = asyncio.create_task(self._sweep_later())

    async def stop_sweep(self) -> None:
        sweep, self._sweep = self._sweep, None
        if sweep is not None:
            sweep.cancel()
            await asyncio.gather(sweep, return_exceptions=True)

    async def stop(self) -> None:
        global _listening
        self._listens = False
        if _listening is not None and _listening[0] is self:
            _listening = None
        await self.stop_sweep()
        building = [*self._added, *self._building.values()]
        for task in building:
            task.cancel()
        await asyncio.gather(*building, return_exceptions=True)

    async def _sweep_later(self) -> None:
        from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild

        await asyncio.sleep(self.SWEEP_DELAY_SECONDS)
        try:
            libraries = await asyncio.to_thread(BookCatalogPrebuild.library_resources)
        except Exception:  # noqa: BLE001 - books still get their index when they are opened
            logger.exception("The libraries could not be listed for the opening indexes")
            return
        await self.sweep([library.base_dir / library.name for library in libraries])

    async def sweep(self, kb_dirs: list[Path]) -> None:
        for kb_dir in kb_dirs:
            try:
                missing = await asyncio.to_thread(_look_through, kb_dir)
            except OSError:
                logger.warning("The library '%s' could not be looked through", kb_dir.name)
                continue
            for path in missing:
                await self.prepare(kb_dir, path)
                await asyncio.sleep(self.SWEEP_PAUSE_SECONDS)


_listening: tuple[OpeningIndexes, asyncio.AbstractEventLoop] | None = None


def files_added(kb_dir: Path, paths: Iterable[Path]) -> None:
    """Build the indexes of files that just came into ``raw/``, without waiting. From any thread.

    Outside a server (a command, a script) nothing happens; the next start builds them.
    """
    if _listening is None:
        return
    indexes, loop = _listening
    with contextlib.suppress(OSError, RuntimeError):  # The server may be stopping.
        kb_dir = kb_dir.resolve()
        raw = (kb_dir / "raw").resolve()
        inside = [path for path in map(Path.resolve, paths) if path.is_relative_to(raw)]
        loop.call_soon_threadsafe(indexes._begin, kb_dir, inside)


def files_moved(kb_dir: Path, names: Iterable[str], to: Path) -> None:
    """``names`` below ``raw/`` are gone, and ``to`` is the file or folder they became."""
    with contextlib.suppress(OSError):  # The sweep at the next start finds the rest.
        for name in names:
            forget(kb_dir, name)
        files_added(kb_dir, [to] if to.is_file() else to.rglob("*"))


__all__ = [
    "OPENING_WAIT_SECONDS",
    "IndexedPdf",
    "OpeningIndexes",
    "files_added",
    "files_moved",
    "find",
    "forget",
    "is_unchanged",
]
