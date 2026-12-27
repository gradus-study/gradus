# MIT-licensed project file (not derived from DeepTutor sources).
"""Loads the dense indexes of the shared libraries after the app starts.

Otherwise the first search of each library waits for its index to be checked and its vectors to be
read from disk. The vectors only fill the page cache: the system gives that memory back when it
needs it, and a search reads them again.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
from pathlib import Path
import threading

from deeptutor.services.rag.kb_paths import resolve_kb_dir

from .index import LOADED_INDEXES, load_index
from .numpy_dense import MANIFEST

logger = logging.getLogger(__name__)

_CHUNK = 8 * 1024 * 1024
#: The app's shutdown waits this long for the library being loaded.
STOP_SECONDS = 10.0


def _codes_bytes(directory: Path) -> int | None:
    """Bytes of the index's vectors, or ``None`` when the version has no index."""
    try:
        manifest = json.loads((directory / MANIFEST).read_bytes())
        return (directory / manifest["codes"]).stat().st_size
    except (OSError, ValueError, KeyError, TypeError):
        return None


def indexes(kb_base_dir: Path) -> list[tuple[Path, int]]:
    """The index folders of the shared libraries and their sizes, textbooks first."""
    from .search import _index_directory

    path = kb_base_dir / "kb_config.json"
    if not path.exists():
        return []
    try:
        entries = json.loads(path.read_text())["knowledge_bases"]
        names = sorted(entries, key=lambda name: entries[name].get("purpose") != "textbook")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        logger.warning("dense_preload_libraries_unread")
        return []
    found = []
    for name in names:
        try:
            directory = _index_directory(resolve_kb_dir(kb_base_dir, name))
        except Exception as exc:  # One library that cannot be found keeps no other from loading.
            logger.warning("dense_preload_library_unread type=%s", type(exc).__name__)
            continue
        size = _codes_bytes(directory) if directory is not None else None
        if size is not None:
            found.append((directory, size))
    return found


def _read_ahead(directory: Path, stop: threading.Event) -> int:
    """Load the index and read its vectors until ``stop`` is set; returns the bytes read."""
    index = load_index(directory)
    read = 0
    with open(index.index.codes.filename, "rb", buffering=0) as handle:
        while not stop.is_set() and (chunk := handle.read(_CHUNK)):
            read += len(chunk)
    return read


def preload(
    kb_base_dir: Path,
    stop: threading.Event,
    *,
    read_ahead: Callable[[Path, threading.Event], int] | None = None,
) -> list[Path]:
    """Load the indexes one after another until ``stop`` is set; returns those loaded."""
    read_ahead = read_ahead or _read_ahead
    loaded: list[Path] = []
    used = 0
    for directory, _ in indexes(kb_base_dir)[:LOADED_INDEXES]:
        if stop.is_set():
            break
        try:
            used += read_ahead(directory, stop)
        except Exception as exc:  # A search loads it again and reports what fails.
            logger.warning("dense_preload_failed type=%s", type(exc).__name__)
            continue
        loaded.append(directory)
    logger.info("dense_preload_done indexes=%s mib=%s", len(loaded), used // (1024 * 1024))
    return loaded


class DensePreload:
    """The preload of one app, on a worker thread that neither startup nor a failure waits for."""

    def __init__(self, kb_base_dir: Path) -> None:
        self._stop = threading.Event()

        async def run() -> list[Path]:
            try:
                return await asyncio.to_thread(preload, kb_base_dir, self._stop)
            except Exception as exc:
                logger.warning("dense_preload_failed type=%s", type(exc).__name__)
                return []

        self.task = asyncio.create_task(run(), name="dense-preload")

    async def stop(self, timeout: float = STOP_SECONDS) -> None:
        """Stop after the block being read and load no further library; wait at most ``timeout`` s."""
        self._stop.set()
        # Cancelling first would end the wait at once and leave the thread reading.
        done, _ = await asyncio.wait({self.task}, timeout=timeout)
        if not done:
            logger.warning("dense_preload_still_running")
            self.task.cancel()


def start(kb_base_dir: Path) -> DensePreload:
    """Start the preload of the libraries in ``kb_base_dir``; call ``stop`` at shutdown."""
    return DensePreload(kb_base_dir)
