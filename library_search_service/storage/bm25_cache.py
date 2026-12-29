"""Bounded process-local BM25 frequencies, versioned by SQLite commit observers."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import atexit
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import sqlite3
from threading import Lock, RLock
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


@lru_cache(maxsize=1)
def _numpy() -> ModuleType:
    # Keep the optional scoring dependency out of the API import path.
    import numpy as np

    return np


class Postings(Mapping[int, int]):
    """Sorted, immutable NumPy columns with scalar access for the reference scorer."""

    def __init__(self, docs: np.ndarray, counts: np.ndarray) -> None:
        np = _numpy()
        # A bytes owner prevents another scorer from re-enabling writes on a shared array.
        self.docs = np.frombuffer(docs.tobytes(), dtype=np.int64)
        self.counts = np.frombuffer(counts.tobytes(), dtype=np.int64)

    @classmethod
    def from_counts(cls, counts: Mapping[int, int]) -> Postings:
        np = _numpy()
        docs = np.array(sorted(counts), dtype=np.int64)
        return cls(docs, np.fromiter((counts[int(doc)] for doc in docs), dtype=np.int64))

    @property
    def nbytes(self) -> int:
        return self.docs.nbytes + self.counts.nbytes

    def __len__(self) -> int:
        return len(self.docs)

    def __iter__(self) -> Iterator[int]:
        return map(int, self.docs)

    def __getitem__(self, doc: int) -> int:
        position = int(self.docs.searchsorted(doc))
        if position == len(self.docs) or self.docs[position] != doc:
            raise KeyError(doc)
        return int(self.counts[position])

    def gather(self, docs: np.ndarray) -> np.ndarray:
        np = _numpy()
        values = np.zeros(len(docs), dtype=np.float64)
        if not len(self.docs):
            return values
        positions = self.docs.searchsorted(docs).clip(max=len(self.docs) - 1)
        valid = self.docs[positions] == docs
        values[valid] = self.counts[positions[valid]]
        return values


class IndexConnection(sqlite3.Connection):
    """A connection carrying the file identity captured when SQLite opened it."""

    index_identity: tuple[str, int, int] | None = None


@dataclass(frozen=True)
class IndexVersion:
    identity: tuple[str, int, int]
    observer: int
    data_version: int


class VocabularyCache:
    """LRU of immutable term frequencies and bounded read-only commit observers.

    SQLite data_version values are comparable only on one connection. Observers
    never write or hold read transactions; their monotonically assigned identity
    prevents reuse of entries after eviction. NumPy postings and document lengths
    share a byte budget so large vocabularies stay bounded.
    """

    def __init__(
        self,
        *,
        max_indexes: int = 16,
        max_terms: int = 512,
        max_bytes: int = 64 * 1024 * 1024,
        max_postings: int | None = None,
    ) -> None:
        self.max_indexes = max_indexes
        self.max_terms = max_terms
        self.max_bytes = max_bytes if max_postings is None else max_postings * 16
        self._lock = RLock()
        self._length_loads: dict[IndexVersion, Future[Postings | None]] = {}
        self._observers: OrderedDict[tuple[str, int, int], tuple[int, sqlite3.Connection, Lock]] = (
            OrderedDict()
        )
        self._entries: OrderedDict[tuple[IndexVersion, str], Postings] = OrderedDict()
        self._lengths: OrderedDict[IndexVersion, Postings] = OrderedDict()
        self._bytes = 0
        self._serial = 0

    @property
    def _postings(self) -> int:
        return sum(map(len, self._entries.values()))

    def version(self, connection: sqlite3.Connection) -> IndexVersion | None:
        """Observe committed writes; unknown, private or replaced files bypass caching."""
        identity = getattr(connection, "index_identity", None)
        if identity is None:
            return None
        path, device, inode = identity
        retired = []
        try:
            stat = Path(path).stat()
            if (stat.st_dev, stat.st_ino) != (device, inode):
                return None
            with self._lock:
                found = self._observers.get(identity)
            if found is None:
                observer = sqlite3.connect(
                    f"{Path(path).as_uri()}?mode=ro", uri=True, check_same_thread=False
                )
                try:
                    observer.execute("PRAGMA data_version").fetchone()
                    stat = Path(path).stat()
                    if (stat.st_dev, stat.st_ino) != (device, inode):
                        observer.close()
                        return None
                except (OSError, sqlite3.Error):
                    observer.close()
                    raise
                with self._lock:
                    found = self._observers.get(identity)
                    if found is None:
                        self._serial += 1
                        found = (self._serial, observer, Lock())
                        self._observers[identity] = found
                    else:
                        retired.append((0, observer, Lock()))
            with self._lock:
                if identity in self._observers:
                    self._observers.move_to_end(identity)
                while len(self._observers) > self.max_indexes:
                    _, evicted = self._observers.popitem(last=False)
                    retired.append(evicted)
            serial, observer, observer_lock = found
            # Only serialize use of this SQLite connection, never cache access.
            with observer_lock:
                version = int(observer.execute("PRAGMA data_version").fetchone()[0])
                return IndexVersion(identity, serial, version)
        except (OSError, sqlite3.Error):
            # Cache availability must not change the scorer's fallback/error behavior.
            return None
        finally:
            for _, observer, observer_lock in retired:
                with observer_lock:
                    observer.close()

    def get(self, version: IndexVersion | None, token: str) -> Postings | None:
        if version is None:
            return None
        with self._lock:
            key = (version, token)
            value = self._entries.get(key)
            if value is not None:
                self._entries.move_to_end(key)
            return value

    def put(self, version: IndexVersion, token: str, counts: Mapping[int, int]) -> None:
        value = counts if isinstance(counts, Postings) else Postings.from_counts(counts)
        with self._lock:
            key = (version, token)
            if key in self._entries or value.nbytes > self.max_bytes:
                return
            self._entries[key] = value
            self._bytes += value.nbytes
            while len(self._entries) > self.max_terms or self._bytes > self.max_bytes:
                _, evicted = self._entries.popitem(last=False)
                self._bytes -= evicted.nbytes

    def lengths(
        self,
        version: IndexVersion | None,
        load: Callable[[], Postings | None],
        *,
        row_count: int,
        candidate_count: int,
    ) -> Postings | None:
        """Reuse affordable lengths; only genuinely small cold queries skip the scan."""
        if version is None:
            return None
        with self._lock:
            if version in self._lengths:
                self._lengths.move_to_end(version)
                return self._lengths[version]
        # A small fraction of a large index can still mean thousands of scalar scores.
        # Defer only when the candidate set is small in both absolute and relative terms.
        # Each row needs two int64 columns; reject oversized arrays before allocating.
        if (
            candidate_count <= 256 and candidate_count * 8 < row_count
        ) or row_count * 16 > self.max_bytes:
            return None
        with self._lock:
            if version in self._lengths:
                return self._lengths[version]
            pending = self._length_loads.get(version)
            owner = pending is None
            if owner:
                pending = Future()
                self._length_loads[version] = pending
        # Neither the SQLite scan nor waiting for another scan holds a cache lock.
        if not owner:
            return pending.result()
        try:
            lengths = load()
            if lengths is None or lengths.nbytes > self.max_bytes:
                pending.set_result(None)
                return None
            with self._lock:
                for old in list(self._lengths):
                    if old.identity == version.identity:
                        self._bytes -= self._lengths.pop(old).nbytes
                self._lengths[version] = lengths
                self._bytes += lengths.nbytes
                while self._bytes > self.max_bytes and self._entries:
                    _, evicted = self._entries.popitem(last=False)
                    self._bytes -= evicted.nbytes
                while len(self._lengths) > self.max_indexes or self._bytes > self.max_bytes:
                    _, evicted = self._lengths.popitem(last=False)
                    self._bytes -= evicted.nbytes
            pending.set_result(lengths)
            return lengths
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self._lock:
                self._length_loads.pop(version, None)

    def clear(self) -> None:
        """Release frequencies and observer connections, including at process exit."""
        with self._lock:
            self._entries.clear()
            self._lengths.clear()
            self._bytes = 0
            observers = list(self._observers.values())
            self._observers.clear()
        for _, observer, observer_lock in observers:
            with observer_lock:
                observer.close()


# Startup applies operator budgets before the first request.
VOCABULARY_CACHE = VocabularyCache()
atexit.register(VOCABULARY_CACHE.clear)
