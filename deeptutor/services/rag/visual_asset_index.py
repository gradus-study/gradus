"""Constant-memory index over a knowledge base's visual asset manifest.

A single KB manifest can be hundreds of megabytes (measured:
155 MB for 72,950 assets).  Decoding it whole costs several times its size in
transient memory (``bytes`` + a 2-or-4-byte-per-character ``str`` + the parsed
records), which peaked at ~735 MB for one student figure request and ~1.2 GB
for ``retrieve_visual``.  This module replaces that with:

* :class:`ManifestRecordStream` — reads the ``assets`` object record by record
  through a sliding text window and :meth:`json.JSONDecoder.raw_decode`, so a
  read never holds more than one chunk plus one record.
* :class:`VisualAssetMemoryIndex` — ``asset_id -> AssetSpan`` (mime, size,
  sha256 and the byte span of the full record).  Spans let a read re-load one
  record with two seeks instead of re-parsing the manifest.
* :class:`VisualAssetIndexCache` — process-wide single-flight build per
  manifest version (path, size, mtime_ns, inode), LRU bounded to two indexes.
* :class:`VisualAssetResolver` — the read policy and its negative-cache state
  machine (see :class:`VisualAssetStatus`).

The manifest itself is never written here; the publish/remove/move paths keep
their whole-file rewrite and are out of scope for this stage.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from functools import partial
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import stat
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, ClassVar

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids an import cycle
    from deeptutor.services.rag.visual_assets import VisualAssetStore

logger = logging.getLogger(__name__)

# A record is a few KiB in practice; anything above this is not a span we read.
# ``VisualAssetResolver`` falls back to a single streaming locate for such a
# record instead of treating it as a replaced manifest.
MAX_SPAN_BYTES = 2 * 1024 * 1024
_HEX_ID_LENGTH = 64


class ManifestCorrupt(OSError):
    """The manifest is structurally invalid: deterministic, not a transient error.

    ``OSError`` keeps every existing caller that already treats an unreadable
    manifest as an I/O failure working; the distinct type lets the cache decide
    between "scan once per version" and "retry the next request".
    """


class ManifestRecordTooLarge(OSError):
    """One record does not fit the streaming window; the rest of the file is fine.

    Raised only by the record scanner, where it degrades that record to "not
    indexed" instead of turning the whole version into ``CORRUPT``: a single
    oversized ``table_html`` must not take every other figure down with it.
    """


@dataclass(frozen=True, slots=True)
class ManifestStamp:
    """Version key of one manifest file."""

    size: int
    mtime_ns: int
    inode: int

    @classmethod
    def from_stat(cls, stat: os.stat_result) -> ManifestStamp:
        return cls(
            size=int(stat.st_size),
            mtime_ns=int(stat.st_mtime_ns),
            inode=int(stat.st_ino),
        )


@dataclass(frozen=True, slots=True)
class ManifestRecord:
    """One manifest entry: its JSON key, the decoded record and its byte span."""

    asset_id: str
    record: dict[str, Any]
    byte_start: int
    byte_end: int


class ManifestRecordStream:
    """Iterate the ``assets`` object of a manifest with bounded memory.

    The stream never decodes the whole document.  It keeps a text window of
    ``chunk_chars`` (plus whatever one record needs) and hands successive
    values to :meth:`json.JSONDecoder.raw_decode`, so escaping, nesting and
    non-BMP characters stay the standard library's problem.  Each yielded
    record carries the byte span of its value, which is what
    :meth:`VisualAssetManifest.read_span` seeks to later.
    """

    CHUNK_CHARS = 1 << 15
    MAX_RECORD_CHARS = 8 << 20
    _WS = " \t\r\n"
    #: How close to the window edge a decode error may be before the window is
    #: assumed to have cut a token in half (the longest such tail is ``\uXXXX``).
    _BOUNDARY_CHARS = 6

    class _Cursor:
        """Sliding window of decoded text plus the byte offset of the read head.

        ``pos`` marks the first unconsumed character; the consumed prefix is
        dropped only when more text is needed, so one record costs one window
        copy instead of a copy per punctuation mark.
        """

        def __init__(self, handle: Any, chunk_chars: int, max_chars: int) -> None:
            self._handle = handle
            self._chunk_chars = chunk_chars
            self._max_chars = max_chars
            self._decoder = json.JSONDecoder()
            self.text = ""
            self.pos = 0
            self.eof = False
            self.byte_pos = 0  # byte offset of ``text[pos]`` in the manifest

        def _grow(self) -> bool:
            if self.eof:
                return False
            if self.pos:
                self.text = self.text[self.pos :]
                self.pos = 0
            try:
                more = self._handle.read(self._chunk_chars)
            except UnicodeDecodeError as exc:
                if exc.end >= len(exc.object):
                    # The file ended mid-character: a short read or a writer
                    # still appending, not a manifest with bad encoding.
                    raise OSError(f"manifest ended mid-character: {exc}") from exc
                raise ManifestCorrupt(f"manifest is not valid UTF-8: {exc}") from exc
            if not more:
                self.eof = True
                return False
            self.text += more
            return True

        def ensure(self, minimum: int) -> bool:
            while len(self.text) - self.pos < minimum:
                if not self._grow():
                    return False
            return True

        def consume(self, count: int) -> None:
            self.byte_pos += len(self.text[self.pos : self.pos + count].encode("utf-8"))
            self.pos += count

        def skip_ws(self) -> None:
            while True:
                text, limit = self.text, len(self.text)
                index = self.pos
                while index < limit and text[index] in ManifestRecordStream._WS:
                    index += 1
                if index > self.pos:
                    self.consume(index - self.pos)
                if self.pos < len(self.text) or not self._grow():
                    return

        def peek(self) -> str:
            return self.text[self.pos : self.pos + 1] if self.ensure(1) else ""

        def expect(self, char: str) -> None:
            self.skip_ws()
            found = self.peek()
            if found == "":
                raise OSError(f"manifest ended before the expected {char!r}")
            if found != char:
                raise ManifestCorrupt(f"unexpected manifest layout near byte {self.byte_pos}")
            self.consume(1)

        def value(self) -> tuple[Any, int, int]:
            """Decode one JSON value; return it with its absolute byte span."""
            self.skip_ws()
            while True:
                window = self.text[self.pos :]
                try:
                    value, end = self._decoder.raw_decode(window)
                except json.JSONDecodeError as exc:
                    if self.eof or not self._cut_by_window(exc, window):
                        raise ManifestCorrupt(
                            f"invalid manifest text near byte {self.byte_pos}: {exc.msg}"
                        ) from exc
                    self._grow_value(window, exc)
                    continue
                if end == len(window) and not self.eof:
                    # ``raw_decode`` happily returns a token the window cut
                    # short (``12345678`` of a longer number, say).  Grow and
                    # decode again so a value is never consumed as a prefix.
                    self._grow_value(window, None)
                    continue
                start = self.byte_pos
                stop = start + len(window[:end].encode("utf-8"))
                self.pos += end
                self.byte_pos = stop
                return value, start, stop

        def _grow_value(self, window: str, exc: json.JSONDecodeError | None) -> None:
            """Enlarge the window for a value that may continue past its edge."""
            if len(window) >= self._max_chars:
                raise ManifestRecordTooLarge(
                    "manifest record exceeds the streaming buffer limit"
                ) from exc
            if not self._grow() and exc is not None:
                # The stream ended inside the value: not a deterministic
                # layout error, so callers may retry on the next request.
                raise OSError(
                    f"manifest ended mid-value near byte {self.byte_pos}: {exc.msg}"
                ) from exc

        @staticmethod
        def _cut_by_window(exc: json.JSONDecodeError, window: str) -> bool:
            """Whether ``exc`` may be a token the window edge cut in half.

            The position rule is deliberately generic: a decoder complaint whose
            position sits in the last few characters may be a split ``\\uXXXX``
            escape, a literal or any other token, whichever message the decoder
            chose.  Growing the window either removes the error or surfaces it
            again at its real position.  An unterminated string is the one case
            the position cannot flag (the decoder reports the opening quote), so
            the window keeps growing until the string closes or the file ends.
            """
            if exc.pos >= len(window) - ManifestRecordStream._BOUNDARY_CHARS:
                return True
            return exc.msg.startswith("Unterminated string")

        def skip_value(self) -> None:
            """Consume one JSON value without decoding it.

            Only used for a record past ``max_record_chars``: such a record
            cannot be held as one window, but the records around it still can,
            so the scan skips it and keeps the rest of the index usable.
            """
            self.skip_ws()
            first = self.peek()
            if first == "":
                raise OSError("manifest ended before a record value")
            if first == '"':
                self._skip_string()
                return
            if first not in "{[":
                while True:
                    text, scan = self.text, self.pos
                    while (
                        scan < len(text)
                        and text[scan] not in ",}]"
                        and text[scan] not in ManifestRecordStream._WS
                    ):
                        scan += 1
                    self.consume(scan - self.pos)
                    if self.pos < len(self.text) or self.eof or not self._grow():
                        return
            depth = 0
            in_string = False
            escaped = False
            while True:
                text, scan = self.text, self.pos
                while scan < len(text):
                    char = text[scan]
                    if in_string:
                        if escaped:
                            escaped = False
                        elif char == "\\":
                            escaped = True
                        elif char == '"':
                            in_string = False
                    elif char == '"':
                        in_string = True
                    elif char in "{[":
                        depth += 1
                    elif char in "}]":
                        depth -= 1
                        if depth == 0:
                            self.consume(scan + 1 - self.pos)
                            return
                    scan += 1
                self.consume(scan - self.pos)
                if not self._grow():
                    raise OSError("manifest ended inside a record value")

        def _skip_string(self) -> None:
            self.consume(1)  # opening quote
            escaped = False
            while True:
                text, scan = self.text, self.pos
                while scan < len(text):
                    char = text[scan]
                    if escaped:
                        escaped = False
                    elif char == "\\":
                        escaped = True
                    elif char == '"':
                        self.consume(scan + 1 - self.pos)
                        return
                    scan += 1
                self.consume(scan - self.pos)
                if not self._grow():
                    raise OSError("manifest ended inside a string")

    def __init__(
        self,
        path: Path,
        *,
        chunk_chars: int | None = None,
        max_record_chars: int | None = None,
    ) -> None:
        self.path = Path(path)
        self.chunk_chars = int(chunk_chars or self.CHUNK_CHARS)
        self.max_record_chars = int(max_record_chars or self.MAX_RECORD_CHARS)
        self.skipped_records = 0

    def __iter__(self) -> Iterator[ManifestRecord]:
        # ``FileNotFoundError`` propagates: callers distinguish "no manifest
        # yet" (``VisualAssetManifest.iter_records``) from "disappeared mid-read".
        self.skipped_records = 0
        with self.path.open("r", encoding="utf-8", newline="") as handle:
            size = os.fstat(handle.fileno()).st_size
            cursor = self._Cursor(handle, self.chunk_chars, self.max_record_chars)
            yield from self._scan(cursor)
            # ``json.loads`` rejects anything after the root object, and a
            # stream that stopped before the file's size is a short read, not a
            # statement about the document's contents.
            cursor.skip_ws()
            if cursor.peek() != "":
                raise ManifestCorrupt(
                    f"unexpected data after the manifest near byte {cursor.byte_pos}"
                )
            if cursor.byte_pos != size:
                raise OSError(
                    f"manifest ended after {cursor.byte_pos} of {size} bytes (short read)"
                )

    def _scan(self, cursor: _Cursor) -> Iterator[ManifestRecord]:
        cursor.expect("{")
        found = False
        while True:
            cursor.skip_ws()
            char = cursor.peek()
            if char == "}":
                cursor.consume(1)
                break
            if char == "":
                raise OSError("manifest ended before its closing brace")
            key = ""
            try:
                key, _start, _stop = cursor.value()
            except ManifestRecordTooLarge:
                cursor.skip_value()
                self.skipped_records += 1
            cursor.expect(":")
            if key == "assets":
                if found:
                    raise ManifestCorrupt("duplicate assets object")
                found = True
                cursor.expect("{")
                yield from self._records(cursor)
            else:
                try:
                    cursor.value()
                except ManifestRecordTooLarge:
                    cursor.skip_value()
                    self.skipped_records += 1
            cursor.skip_ws()
            separator = cursor.peek()
            if separator == ",":
                cursor.consume(1)
            elif separator == "":
                raise OSError("manifest ended before its closing brace")
            elif separator != "}":
                raise ManifestCorrupt(f"unexpected manifest layout near byte {cursor.byte_pos}")
        if not found:
            raise ManifestCorrupt("missing assets")

    def _records(self, cursor: _Cursor) -> Iterator[ManifestRecord]:
        while True:
            cursor.skip_ws()
            char = cursor.peek()
            if char == "}":
                cursor.consume(1)
                return
            if char == "":
                raise OSError("manifest ended before its closing brace")
            key = ""
            oversize = False
            try:
                key, _key_start, _key_stop = cursor.value()
            except ManifestRecordTooLarge:
                cursor.skip_value()
                oversize = True
            cursor.expect(":")
            record: dict[str, Any] | None = None
            start = stop = 0
            try:
                value, start, stop = cursor.value()
            except ManifestRecordTooLarge:
                cursor.skip_value()
                oversize = True
            else:
                if not isinstance(value, dict):
                    raise ManifestCorrupt("invalid record")
                record = value
            if oversize:
                # Degrade this one record; a streaming locate can still read it.
                self.skipped_records += 1
            else:
                assert record is not None
                yield ManifestRecord(
                    asset_id=str(key),
                    record=record,
                    byte_start=start,
                    byte_end=stop,
                )
            cursor.skip_ws()
            separator = cursor.peek()
            if separator == ",":
                cursor.consume(1)
            elif separator == "":
                raise OSError("manifest ended before its closing brace")
            elif separator != "}":
                raise ManifestCorrupt(f"unexpected manifest layout near byte {cursor.byte_pos}")


@dataclass(frozen=True, slots=True)
class AssetSpan:
    """What a read needs to locate and verify one asset without a full parse."""

    mime: str
    size: int | None
    sha256: str
    start: int
    end: int


class VisualAssetManifest:
    """One KB's ``visual_assets/manifest.json``: version stamp, stream and spans."""

    def __init__(self, kb_dir: Path, root: Path, *, chunk_chars: int | None = None) -> None:
        self.kb_dir = Path(kb_dir)
        self.root = Path(root)
        self.path = self.root / "manifest.json"
        self.kb_name = self.kb_dir.name
        self.chunk_chars = chunk_chars

    @property
    def key(self) -> str:
        return str(self.path)

    def unsafe(self) -> bool:
        """Whether the asset directory escapes the KB or is reached by a symlink."""
        try:
            return self.root.is_symlink() or not self.root.resolve().is_relative_to(
                self.kb_dir.resolve()
            )
        except OSError:
            return True

    def stamp(self) -> ManifestStamp | None:
        """Current version stamp, or ``None`` when the manifest does not exist."""
        if self.path.is_symlink():
            raise OSError("Visual asset manifest must not be a symbolic link")
        try:
            return ManifestStamp.from_stat(self.path.stat())
        except FileNotFoundError:
            return None

    def iter_records(self) -> Iterator[ManifestRecord]:
        """Stream every record; a manifest that does not exist yet is empty.

        A missing manifest is an empty library, not an unreadable one, so scans
        (coverage, ``find``, ``records()``) match the old ``_read_manifest()``
        read semantics.  A manifest that disappears or breaks *during* the scan
        still raises, so callers never mistake a truncated scan for the truth.
        """
        if self.path.is_symlink():
            raise OSError("Visual asset manifest must not be a symbolic link")
        if self.stamp() is None:
            return iter(())
        return iter(ManifestRecordStream(self.path, chunk_chars=self.chunk_chars))

    def locate(self, asset_id: str) -> ManifestRecord | None:
        for item in self.iter_records():
            if item.asset_id == asset_id and item.record.get("asset_id") == asset_id:
                return item
        return None

    def read_span(
        self, span: AssetSpan, asset_id: str, stamp: ManifestStamp | None
    ) -> dict[str, Any] | None:
        """Re-read one record from its byte span, refusing a replaced manifest."""
        length = span.end - span.start
        if stamp is None or length <= 0 or length > MAX_SPAN_BYTES:
            return None
        try:
            with self.path.open("rb") as handle:
                if ManifestStamp.from_stat(os.fstat(handle.fileno())) != stamp:
                    return None
                handle.seek(span.start)
                raw = handle.read(length)
            record = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) and record.get("asset_id") == asset_id else None


class VisualAssetIndex(ABC):
    """Slim per-asset index: ``asset_id`` to the span of its full record."""

    @abstractmethod
    def lookup(self, asset_id: str) -> AssetSpan | None:
        """The span of ``asset_id``, or ``None`` when the manifest has no such asset."""

    @abstractmethod
    def __len__(self) -> int:
        """Number of manifest records covered by this index."""

    @property
    @abstractmethod
    def byte_size(self) -> int:
        """Approximate resident size, used to bound the process-wide cache."""


class VisualAssetMemoryIndex(VisualAssetIndex):
    """In-memory index: 32-byte keys to :class:`AssetSpan` values."""

    CONDITION_BYTES = 96  # dict slot, int fields and shared mime strings

    def __init__(self) -> None:
        self._entries: dict[bytes, AssetSpan] = {}
        self._unindexed = 0
        self._bytes = 0

    @classmethod
    def build(cls, manifest: VisualAssetManifest) -> VisualAssetMemoryIndex:
        index = cls()
        index.extend(manifest.iter_records())
        return index

    @staticmethod
    def key_for(asset_id: str) -> bytes | None:
        """The compact index key of a hex asset id, else ``None``."""
        if not isinstance(asset_id, str) or len(asset_id) != _HEX_ID_LENGTH:
            return None
        try:
            return bytes.fromhex(asset_id)
        except ValueError:
            return None

    def extend(self, records: Iterable[ManifestRecord]) -> None:
        for item in records:
            self.add(item)

    def add(self, item: ManifestRecord) -> None:
        key = self.key_for(item.asset_id)
        record = item.record
        if key is None or record.get("asset_id") != item.asset_id:
            # A record whose JSON key and asset_id disagree cannot be addressed
            # by ``read``; count it so ``len()`` still matches the manifest.
            self._unindexed += 1
            return
        size = record.get("size")
        span = AssetSpan(
            mime=str(record.get("mime_type") or ""),
            size=size if isinstance(size, int) and not isinstance(size, bool) else None,
            sha256=str(record.get("image_sha256") or ""),
            start=item.byte_start,
            end=item.byte_end,
        )
        self._entries[key] = span
        self._bytes += (
            sys.getsizeof(key)
            + sys.getsizeof(span)
            + sys.getsizeof(span.sha256)
            + self.CONDITION_BYTES
        )

    def lookup(self, asset_id: str) -> AssetSpan | None:
        key = self.key_for(asset_id)
        return None if key is None else self._entries.get(key)

    def __len__(self) -> int:
        return len(self._entries) + self._unindexed

    @property
    def byte_size(self) -> int:
        return self._bytes


class VisualAssetStatus(str, Enum):
    """Outcome of an index lookup or a verified read.

    ``READY``-index lookups reuse ``OK``; the caller checks ``index is not None``.
    """

    OK = "ok"
    NOT_FOUND = "not_found"
    INVALID = "invalid"
    ABSENT = "absent"
    CORRUPT = "corrupt"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class VisualAssetIndexResult:
    """A cache lookup: the ready index, or why it cannot be served right now."""

    status: VisualAssetStatus
    index: VisualAssetIndex | None = None
    stamp: ManifestStamp | None = None
    reason: str = ""
    retry_after: float | None = None


@dataclass(frozen=True, slots=True)
class VisualAssetRead:
    """One resolved asset read, typed so adapters can map it to a status code."""

    status: VisualAssetStatus
    record: dict[str, Any] | None = None
    data: bytes | None = None
    reason: str = ""
    retry_after: float | None = None

    @property
    def ok(self) -> bool:
        return self.status is VisualAssetStatus.OK and self.data is not None


@dataclass
class _VisualAssetIndexEntry:
    """One cache slot: a built index or a deterministic (version-pinned) failure."""

    status: VisualAssetStatus
    stamp: ManifestStamp | None = None
    index: VisualAssetIndex | None = None
    reason: str = ""


class VisualAssetIndexCache:
    """Process-wide slim indexes, one per manifest version, single-flight.

    Caching policy (the negative-cache state machine):

    * ``OK``       — a built index; LRU bounded by count and bytes.
    * ``CORRUPT``  — deterministic manifest damage; kept under the version stamp
      so the file is scanned and warned about once per version, and recovers as
      soon as the stamp changes.
    * ``ABSENT``   — no manifest yet; kept for a short TTL so a first request
      does not stat on every image.  Absences live in their own TTL map, so a
      KB without a manifest never takes an index slot from a healthy one.
    * ``UNAVAILABLE`` — transient ``OSError`` (EIO, EMFILE, EACCES, a short
      read); never cached, and the next request retries after a short backoff.
      A transient failure can therefore never pin a KB to "not found".
    """

    MAX_ENTRIES = 2
    MAX_BYTES = 96 * 1024 * 1024
    ABSENT_TTL = 1.0
    MAX_ABSENT_ENTRIES = 64
    UNAVAILABLE_BACKOFF = 0.25
    RETRY_AFTER = 1.0

    _shared: ClassVar[VisualAssetIndexCache | None] = None
    _shared_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        *,
        max_entries: int | None = None,
        max_bytes: int | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_entries = int(max_entries if max_entries is not None else self.MAX_ENTRIES)
        self.max_bytes = int(max_bytes if max_bytes is not None else self.MAX_BYTES)
        # Injectable monotonic clock: tests step the TTL and backoff instead of
        # sleeping, so a loaded CI host cannot flip a timing assertion.
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _VisualAssetIndexEntry] = OrderedDict()
        self._absent: OrderedDict[str, float] = OrderedDict()
        self._build_locks: dict[str, threading.Lock] = {}
        self._failures: dict[str, float] = {}

    @classmethod
    def shared(cls) -> VisualAssetIndexCache:
        with cls._shared_lock:
            if cls._shared is None:
                cls._shared = cls()
            return cls._shared

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._absent.clear()
            self._failures.clear()

    def prewarm(self, manifest: VisualAssetManifest) -> VisualAssetIndexResult:
        """Build the index ahead of the first image request (best effort)."""
        return self.get(manifest)

    def get(
        self,
        manifest: VisualAssetManifest,
        *,
        build: Callable[[], VisualAssetIndex] | None = None,
        _attempt: int = 0,
    ) -> VisualAssetIndexResult:
        key = manifest.key
        now = self._clock()
        with self._lock:
            expires_at = self._absent.get(key)
            if expires_at is not None:
                if now < expires_at:
                    return VisualAssetIndexResult(
                        VisualAssetStatus.ABSENT, reason="manifest missing"
                    )
                self._absent.pop(key, None)
            cached = self._entries.get(key)
            usable = (
                cached if cached is not None and cached.status is VisualAssetStatus.OK else None
            )
        try:
            stamp = manifest.stamp()
        except ManifestCorrupt as exc:
            return self._corrupt(manifest, None, exc)
        except OSError as exc:
            if usable is not None:
                # The index is still valid for the version it was built from:
                # ``read_span`` re-verifies the stamp before serving a record,
                # so one transient ``stat`` error must not fail the request.
                return self._result(usable)
            return self._unavailable(manifest, exc)
        if stamp is None:
            with self._lock:
                self._absent[key] = now + self.ABSENT_TTL
                while len(self._absent) > self.MAX_ABSENT_ENTRIES:
                    self._absent.popitem(last=False)
            return VisualAssetIndexResult(VisualAssetStatus.ABSENT, reason="manifest missing")
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None and cached.stamp == stamp:
                self._entries.move_to_end(key)
                return self._result(cached)
            self._absent.pop(key, None)
            # The backoff applies only when there is nothing to serve: a
            # healthy cached index above is never masked by a recent failure.
            failed_at = self._failures.get(key)
            if failed_at is not None and now - failed_at < self.UNAVAILABLE_BACKOFF:
                return VisualAssetIndexResult(
                    VisualAssetStatus.UNAVAILABLE, reason="recent read failure"
                )
            build_lock = self._build_locks.setdefault(key, threading.Lock())
        with build_lock:  # single flight: later callers wait, then hit the cache
            with self._lock:
                cached = self._entries.get(key)
                if cached is not None and cached.stamp == stamp:
                    self._entries.move_to_end(key)
                    return self._result(cached)
            try:
                index = (build or partial(VisualAssetMemoryIndex.build, manifest))()
            except ManifestCorrupt as exc:
                return self._corrupt(manifest, stamp, exc)
            except OSError as exc:
                return self._unavailable(manifest, exc)
            try:
                current = manifest.stamp()
            except OSError:
                current = None
            if current != stamp:
                # The manifest was replaced while it was being scanned: the spans
                # belong to a version that no longer exists.  Retry *after*
                # releasing ``build_lock``: it is not reentrant, so recursing
                # from inside the ``with`` block would deadlock the caller.
                replaced = True
            else:
                replaced = False
                with self._lock:
                    self._entries[key] = _VisualAssetIndexEntry(
                        status=VisualAssetStatus.OK, stamp=stamp, index=index
                    )
                    self._entries.move_to_end(key)
                    self._failures.pop(key, None)
                    self._evict_locked()
        if replaced:
            if _attempt == 0:
                return self.get(manifest, build=build, _attempt=1)
            return self._unavailable(
                manifest, OSError("manifest replaced while it was being scanned")
            )
        return VisualAssetIndexResult(VisualAssetStatus.OK, index=index, stamp=stamp)

    def complete(
        self,
        manifest: VisualAssetManifest,
        stamp: ManifestStamp | None,
        *,
        build: Callable[[], VisualAssetIndex] | None = None,
    ) -> VisualAssetIndexResult:
        """A span read found the manifest replaced: drop the entry and rebuild."""
        with self._lock:
            entry = self._entries.get(manifest.key)
            if entry is not None and (stamp is None or entry.stamp == stamp):
                # Only drop the version this read failed against: a concurrent
                # caller may already have installed the replacement's index.
                self._entries.pop(manifest.key, None)
        if stamp is None:
            return VisualAssetIndexResult(VisualAssetStatus.UNAVAILABLE, reason="manifest replaced")
        return self.get(manifest, build=build)

    def _result(self, entry: _VisualAssetIndexEntry) -> VisualAssetIndexResult:
        retry_after = (
            self.RETRY_AFTER
            if entry.status in {VisualAssetStatus.CORRUPT, VisualAssetStatus.UNAVAILABLE}
            else None
        )
        return VisualAssetIndexResult(
            entry.status,
            index=entry.index,
            stamp=entry.stamp,
            reason=entry.reason,
            retry_after=retry_after,
        )

    def _corrupt(
        self,
        manifest: VisualAssetManifest,
        stamp: ManifestStamp | None,
        exc: BaseException,
    ) -> VisualAssetIndexResult:
        logger.warning("Cannot read source figures for KB '%s': %s", manifest.kb_name, exc)
        if stamp is None:
            with self._lock:
                self._failures[manifest.key] = self._clock()
        else:
            with self._lock:
                self._entries[manifest.key] = _VisualAssetIndexEntry(
                    status=VisualAssetStatus.CORRUPT, stamp=stamp, reason=str(exc)
                )
                self._entries.move_to_end(manifest.key)
                self._absent.pop(manifest.key, None)
                self._evict_locked()
        return VisualAssetIndexResult(
            VisualAssetStatus.CORRUPT,
            stamp=stamp,
            reason=str(exc),
            retry_after=self.RETRY_AFTER,
        )

    def _unavailable(
        self, manifest: VisualAssetManifest, exc: BaseException
    ) -> VisualAssetIndexResult:
        logger.warning("Cannot read source figures for KB '%s': %s", manifest.kb_name, exc)
        with self._lock:
            self._failures[manifest.key] = self._clock()
        return VisualAssetIndexResult(
            VisualAssetStatus.UNAVAILABLE,
            reason=str(exc),
            retry_after=self.RETRY_AFTER,
        )

    def _evict_locked(self) -> None:
        while len(self._entries) > max(1, self.max_entries):
            self._entries.popitem(last=False)
        while len(self._entries) > 1:
            total = sum(
                entry.index.byte_size if entry.index is not None else 0
                for entry in self._entries.values()
            )
            if total <= self.max_bytes:
                return
            self._entries.popitem(last=False)


class VisualAssetResolver:
    """Resolve one ``asset_id`` into a verified record and image bytes.

    Order: an optional row hint from the caller's ``visual_blocks`` row, then the
    slim index plus a single-record span read.  The bytes are always checked
    against the record's mime, size and sha256.
    """

    def __init__(self, store: VisualAssetStore, cache: VisualAssetIndexCache | None = None) -> None:
        self.store = store
        self.manifest: VisualAssetManifest = store.manifest
        self.cache = cache or VisualAssetIndexCache.shared()

    @staticmethod
    def _module() -> Any:
        # Late import: ``visual_assets`` owns the byte verification helpers that
        # its tests monkeypatch (``MAX_IMAGE_BYTES``, ``_image_bytes``).
        from deeptutor.services.rag import visual_assets

        return visual_assets

    def record(self, asset_id: str) -> VisualAssetRead:
        """The full manifest record of one asset, without touching the image file."""
        status, record, reason, retry_after = self._locate(asset_id)
        return VisualAssetRead(status, record=record, reason=reason, retry_after=retry_after)

    def resolve(self, asset_id: str, *, row: Mapping[str, Any] | None = None) -> VisualAssetRead:
        """Verified image bytes, or the typed reason they cannot be served."""
        module = self._module()
        if not module._ID_RE.fullmatch(asset_id or ""):
            return VisualAssetRead(VisualAssetStatus.NOT_FOUND, reason="malformed asset id")
        if self.manifest.unsafe() or self.manifest.path.is_symlink():
            # Same outward answer as before: an unsafe asset root is not an asset.
            return VisualAssetRead(VisualAssetStatus.NOT_FOUND, reason="unsafe asset root")
        record = self._row_record(asset_id, row)
        if record is None:
            located = self.record(asset_id)
            if located.status is not VisualAssetStatus.OK:
                return located
            record = located.record
        assert record is not None
        mime = record.get("mime_type")
        if mime not in module._MIME_EXT:
            return VisualAssetRead(
                VisualAssetStatus.INVALID, record=record, reason="unsupported mime type"
            )
        path = self.store._path(asset_id, mime)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return VisualAssetRead(
                VisualAssetStatus.NOT_FOUND, record=record, reason="image file missing"
            )
        except OSError as exc:
            # ``Path.is_file()`` swallows ``OSError`` and reads as "missing";
            # an EIO must stay retriable instead of turning into a 404.
            return VisualAssetRead(
                VisualAssetStatus.UNAVAILABLE,
                record=record,
                reason=str(exc),
                retry_after=VisualAssetIndexCache.RETRY_AFTER,
            )
        if not stat.S_ISREG(info.st_mode):
            return VisualAssetRead(
                VisualAssetStatus.NOT_FOUND, record=record, reason="image file missing"
            )
        try:
            loaded = module._image_bytes(path)
        except OSError as exc:
            return VisualAssetRead(
                VisualAssetStatus.UNAVAILABLE,
                record=record,
                reason=str(exc),
                retry_after=VisualAssetIndexCache.RETRY_AFTER,
            )
        if loaded is None or loaded[1] != mime:
            return VisualAssetRead(
                VisualAssetStatus.INVALID, record=record, reason="image bytes are invalid"
            )
        data = loaded[0]
        if len(data) != record.get("size") or sha256(data).hexdigest() != record.get(
            "image_sha256"
        ):
            return VisualAssetRead(
                VisualAssetStatus.INVALID, record=record, reason="image bytes changed"
            )
        return VisualAssetRead(VisualAssetStatus.OK, record=record, data=data)

    def _locate(
        self, asset_id: str
    ) -> tuple[VisualAssetStatus, dict[str, Any] | None, str, float | None]:
        module = self._module()
        if not module._ID_RE.fullmatch(asset_id or ""):
            return VisualAssetStatus.NOT_FOUND, None, "malformed asset id", None
        if self.manifest.unsafe() or self.manifest.path.is_symlink():
            return VisualAssetStatus.NOT_FOUND, None, "unsafe asset root", None
        for attempt in range(2):
            result = self.cache.get(self.manifest, build=self.store._scan_manifest)
            if result.status is not VisualAssetStatus.OK or result.index is None:
                return result.status, None, result.reason, result.retry_after
            span = result.index.lookup(asset_id)
            if span is None:
                return VisualAssetStatus.NOT_FOUND, None, "asset not in manifest", None
            if span.end - span.start > MAX_SPAN_BYTES:
                # One oversized record (a long ``table_html``, say) is not a
                # replaced manifest: stream to that record alone and leave the
                # index in place, so the next request stays warm.
                located = self.manifest.locate(asset_id)
                if located is not None:
                    return VisualAssetStatus.OK, located.record, "", None
                return (
                    VisualAssetStatus.UNAVAILABLE,
                    None,
                    "asset record could not be read",
                    VisualAssetIndexCache.RETRY_AFTER,
                )
            record = self.manifest.read_span(span, asset_id, result.stamp)
            if record is not None:
                return VisualAssetStatus.OK, record, "", None
            if attempt:
                break
            # The manifest changed between the index build and the span read.
            self.cache.complete(self.manifest, result.stamp, build=self.store._scan_manifest)
        return (
            VisualAssetStatus.UNAVAILABLE,
            None,
            "asset record could not be read",
            VisualAssetIndexCache.RETRY_AFTER,
        )

    @staticmethod
    def _row_record(asset_id: str, row: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        module = VisualAssetResolver._module()
        mime, size, digest = row.get("mime_type"), row.get("size"), row.get("image_sha256")
        if (
            mime in module._MIME_EXT
            and isinstance(size, int)
            and not isinstance(size, bool)
            and isinstance(digest, str)
            and module._ID_RE.fullmatch(digest)
        ):
            return {
                "asset_id": asset_id,
                "mime_type": mime,
                "size": size,
                "image_sha256": digest,
            }
        return None


class VisualAssetRecordsView(Mapping[str, dict[str, Any]]):
    """Lazy read-only ``Mapping`` over a manifest's records.

    Iteration and lookups stream the manifest, so ``records()`` no longer
    materialises every record (measured: 156 MB).  ``len`` and
    ``__getitem__`` use the slim index.  ``dict(store.records().items())``
    copies in one streaming pass; ``dict(store.records())`` still works but
    walks ``keys()`` and calls ``__getitem__`` once per key (one open, seek and
    ``json.loads`` each), which is slow on a 70,000-record manifest.

    A manifest that cannot be read raises ``OSError`` from iteration, ``len``
    and ``__getitem__`` rather than pretending to be an empty mapping; ``get``
    keeps its never-raises contract and logs instead.
    """

    def __init__(
        self,
        manifest: VisualAssetManifest,
        cache: VisualAssetIndexCache,
        *,
        usable: bool = True,
    ) -> None:
        self._manifest = manifest
        self._cache = cache
        self._usable = usable

    def __iter__(self) -> Iterator[str]:
        if not self._usable:
            return
        for item in self._manifest.iter_records():
            yield item.asset_id

    def __getitem__(self, asset_id: str) -> dict[str, Any]:
        if not self._usable:
            raise KeyError(asset_id)
        # Fast path: the slim index plus one span read (two seeks), so a lookup
        # on a 155 MB manifest does not stream it end to end.
        result = self._cache.get(self._manifest)
        if result.status is VisualAssetStatus.OK and result.index is not None:
            span = result.index.lookup(asset_id)
            if span is not None:
                record = self._manifest.read_span(span, asset_id, result.stamp)
                if record is not None:
                    return record
        item = self._manifest.locate(asset_id)
        if item is None:
            raise KeyError(asset_id)
        return item.record

    def __len__(self) -> int:
        if not self._usable:
            return 0
        result = self._cache.get(self._manifest)
        if result.status is VisualAssetStatus.ABSENT:
            # The absence TTL can overlap a just-published manifest, so count
            # the stream instead of reporting zero for a readable file.
            return sum(1 for _ in self._manifest.iter_records())
        if result.status is not VisualAssetStatus.OK or result.index is None:
            raise OSError(result.reason or "Visual asset manifest is unreadable")
        return len(result.index)

    def items(self) -> Iterator[tuple[str, dict[str, Any]]]:
        if not self._usable:
            return
        for item in self._manifest.iter_records():
            yield item.asset_id, item.record

    def values(self) -> Iterator[dict[str, Any]]:
        if not self._usable:
            return
        for item in self._manifest.iter_records():
            yield item.record

    def get(self, asset_id: str, default: Any = None) -> Any:
        try:
            return self[asset_id]
        except KeyError:
            return default
        except OSError as exc:
            logger.warning(
                "Cannot read visual asset record %s from KB '%s': %s",
                asset_id,
                self._manifest.kb_name,
                exc,
            )
            return default
