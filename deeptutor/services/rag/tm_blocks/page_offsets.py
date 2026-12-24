# MIT-licensed project file (not derived from DeepTutor sources).
"""Byte offsets of the pages inside one ``tm_blocks`` file.

A parsed book can be a couple of hundred megabytes of JSON, so a reader that
wants one page must neither decode the document nor walk it again for every
page. The file is scanned once, in fixed-size chunks and with one compiled
pattern, and later reads seek straight to the page they want.
"""

from __future__ import annotations

from array import array
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import Future
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import threading
from typing import Any, BinaryIO

SCAN_CHUNK_BYTES = 1024 * 1024
#: No readable page comes near this; it bounds one request's memory.
MAX_PAGE_BYTES = 8 * 1024 * 1024
MAX_HEADER_BYTES = 1024 * 1024
MAX_PAGES = 100_000
INDEX_CACHE_SIZE = 64

# ``TmBlocksCache.store`` writes model fields in declaration order, so a page
# object always opens with these two members. The quotes are unescaped, hence
# text inside a JSON string can never match.
_PAGE_START = re.compile(
    rb'\{\s{0,32}"page_index"\s{0,32}:\s{0,32}(\d{1,9})\s{0,32},\s{0,32}"page_label"'
)
#: Longer than any match, so a page start split between chunks is still found.
_OVERLAP_BYTES = 256


class TmBlocksChangedError(OSError):
    """The file changed while it was being read; asking again can succeed."""


@dataclass(frozen=True, slots=True)
class PageOffsets:
    """Where each page starts, plus the document's source identity.

    ``source`` is ``None`` for a file that is not a readable ``tm_blocks``
    document. That answer is cached too, so a bad file is scanned only once.
    """

    size: int
    source: dict[str, str] | None = None
    page_indexes: array[int] = field(default_factory=lambda: array("q"))
    starts: array[int] = field(default_factory=lambda: array("q"))

    def span(self, page_index: int) -> tuple[int, int] | None:
        """The bytes from one page's start up to the next page's start."""
        try:
            at = self.page_indexes.index(page_index)
        except ValueError:
            return None
        end = self.starts[at + 1] if at + 1 < len(self.starts) else self.size
        return self.starts[at], end


class PageOffsetScanner:
    """Build :class:`PageOffsets` in one bounded pass over a file."""

    def scan(self, handle: BinaryIO, size: int) -> PageOffsets:
        page_indexes, starts = array("q"), array("q")
        for start, page_index in self._page_starts(handle, size):
            if len(starts) >= MAX_PAGES:
                return PageOffsets(size=size)
            starts.append(start)
            page_indexes.append(page_index)
        source = self._source(handle, starts[0]) if starts else None
        if source is None:
            return PageOffsets(size=size)
        return PageOffsets(size=size, source=source, page_indexes=page_indexes, starts=starts)

    @staticmethod
    def _page_starts(handle: BinaryIO, size: int) -> Iterator[tuple[int, int]]:
        handle.seek(0)
        tail = b""
        position = 0
        last = -1
        while chunk := handle.read(SCAN_CHUNK_BYTES):
            window = tail + chunk
            base = position - len(tail)
            for match in _PAGE_START.finditer(window):
                start = base + match.start()
                # A match inside the overlap was already reported.
                if start > last:
                    last = start
                    yield start, int(match.group(1))
            position += len(chunk)
            tail = window[-_OVERLAP_BYTES:]
        if position != size:
            raise TmBlocksChangedError("tm_blocks changed while reading")

    @staticmethod
    def _source(handle: BinaryIO, first_start: int) -> dict[str, str] | None:
        """Decode what precedes the first page, closed as an empty page list.

        This only parses when that page really is the first element of the
        document's own trailing ``pages`` list.
        """
        if first_start > MAX_HEADER_BYTES:
            return None
        handle.seek(0)
        try:
            header = json.loads(handle.read(first_start) + b"]}")
        except ValueError:
            return None
        if not isinstance(header, dict) or header.get("pages") != []:
            return None
        source = header.get("source")
        if not isinstance(source, dict):
            return None
        return {str(key): str(value) for key, value in source.items()}


class PageOffsetCache:
    """Bounded LRU of page offsets; concurrent first readers share one scan."""

    def __init__(self, *, max_entries: int = INDEX_CACHE_SIZE) -> None:
        self._max_entries = max(1, int(max_entries))
        self._entries: OrderedDict[tuple[str, int, int], PageOffsets] = OrderedDict()
        self._building: dict[tuple[str, int, int], Future[PageOffsets]] = {}
        self._lock = threading.Lock()
        self._scanner = PageOffsetScanner()

    def __len__(self) -> int:
        return len(self._entries)

    def offsets(self, path: Path, handle: BinaryIO) -> PageOffsets:
        # Stat the open handle, not the path: ``store`` replaces files, and the
        # offsets must describe the very bytes this handle will return.
        stamp = os.fstat(handle.fileno())
        key = (str(path), stamp.st_mtime_ns, stamp.st_size)
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
                return cached
            pending = self._building.get(key)
            if pending is None:
                building: Future[PageOffsets] = Future()
                self._building[key] = building
        if pending is not None:
            return pending.result()
        try:
            built = self._scanner.scan(handle, stamp.st_size)
        except BaseException as exc:
            with self._lock:
                del self._building[key]
            building.set_exception(exc)
            raise
        with self._lock:
            self._entries[key] = built
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            del self._building[key]
        building.set_result(built)
        return built


class TmBlocksPageFile:
    """Read single page objects of ``tm_blocks`` files by offset."""

    def __init__(self, cache: PageOffsetCache | None = None) -> None:
        self._cache = cache if cache is not None else PageOffsetCache()
        self._decoder = json.JSONDecoder()

    def read(self, path: Path, page_index: int) -> tuple[dict[str, Any], dict[str, str]] | None:
        """Return ``(page object, source identity)``, or ``None`` when absent.

        ``OSError`` propagates: a failed read says nothing about the page.
        """
        with open(path, "rb") as handle:
            offsets = self._cache.offsets(path, handle)
            span = offsets.span(page_index)
            if offsets.source is None or span is None:
                return None
            start, end = span
            length = min(end - start, MAX_PAGE_BYTES)
            handle.seek(start)
            data = handle.read(length)
        if len(data) != length:
            raise TmBlocksChangedError("tm_blocks changed while reading")
        try:
            # The span ends with a comma or the rest of the document, which
            # ``raw_decode`` leaves alone.
            page, _end = self._decoder.raw_decode(data.decode("utf-8", errors="replace"))
        except ValueError:
            return None
        return (page, offsets.source) if isinstance(page, dict) else None


__all__ = [
    "INDEX_CACHE_SIZE",
    "MAX_PAGE_BYTES",
    "PageOffsetCache",
    "PageOffsetScanner",
    "PageOffsets",
    "SCAN_CHUNK_BYTES",
    "TmBlocksChangedError",
    "TmBlocksPageFile",
]
