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

from deeptutor.services.rag.kb_paths import resolve_kb_dir

from .index import LOADED_INDEXES, load_index
from .numpy_dense import MANIFEST

logger = logging.getLogger(__name__)

_CHUNK = 8 * 1024 * 1024


def _array_bytes(directory: Path) -> int | None:
    """Bytes of the index's vectors and ids, or ``None`` when the version has no index."""
    try:
        manifest = json.loads((directory / MANIFEST).read_bytes())
        names = [manifest["codes"], manifest["ids"], manifest["list_order"]]
        return sum((directory / name).stat().st_size for name in names)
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
        size = _array_bytes(directory) if directory is not None else None
        if size is not None:
            found.append((directory, size))
    return found


def _read_ahead(directory: Path) -> None:
    index = load_index(directory)
    with open(index.index.codes.filename, "rb", buffering=0) as handle:
        while handle.read(_CHUNK):
            pass


def preload(kb_base_dir: Path, *, read_ahead: Callable[[Path], None] = _read_ahead) -> list[Path]:
    """Load the indexes one after another; returns those loaded."""
    loaded: list[Path] = []
    used = 0
    for directory, size in indexes(kb_base_dir)[:LOADED_INDEXES]:
        try:
            read_ahead(directory)
        except Exception as exc:  # A search loads it again and reports what fails.
            logger.warning("dense_preload_failed type=%s", type(exc).__name__)
            continue
        used += size
        loaded.append(directory)
    logger.info("dense_preload_done indexes=%s mib=%s", len(loaded), used // (1024 * 1024))
    return loaded


def start(kb_base_dir: Path) -> asyncio.Task[list[Path]]:
    """Preload on a worker thread; the app neither waits for it nor fails with it."""

    async def run() -> list[Path]:
        try:
            return await asyncio.to_thread(preload, kb_base_dir)
        except Exception as exc:
            logger.warning("dense_preload_failed type=%s", type(exc).__name__)
            return []

    return asyncio.create_task(run(), name="dense-preload")
