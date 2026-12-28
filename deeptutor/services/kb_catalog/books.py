# MIT-licensed project file (not derived from DeepTutor sources).
"""One read-only catalogue over every local library the caller may read.

The catalogue answers "which books do I have, and how far did OCR get" without
touching book content: bibliographic fields come from each KB's
``doc_meta.json``, OCR state from the incremental queue joined (by the sha256
each side already recorded) to the raw documents, and the page count from the
OCR cache entry of that recorded sha (``<state>/work/<sha16>/meta.json``), or
from the length the bibliographic step published in the entry's ``bib.page_count``
when the stock pipeline never wrote an OCR work entry, or from the page catalog
of the published index for libraries that have neither.

Request-path rules:

* no document content is read and no sha256 is computed — a raw document without a
  recorded sha simply has no page count and no sha-based queue match;
* every library comes from :mod:`deeptutor.multi_user.knowledge_access`, so the
  shared-library read rule, grants and workspace selections are the same ones
  chat retrieval and the KB list use;
* non-admin responses never carry an OCR error message, an attempt count,
  upload references or a local path.

The module is class-based: caches, lookups, search and assembly are all
methods on the classes below.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
import hashlib
import json
import logging
import mmap
import os
from pathlib import Path
import re
import threading
from typing import Any, ClassVar
import unicodedata

from deeptutor.core.errors import AccessError
from deeptutor.knowledge.kb_types import SUBAGENT_KB_TYPE, is_connected_kb
from deeptutor.knowledge.manifest import iter_kb_documents
from deeptutor.services.rag.book_meta import clean_filename, normalize_isbn
from deeptutor.services.rag.book_meta_merge import SubtitleEdition
from deeptutor.services.rag.book_meta_publish import NO_AUTHOR_KINDS, WIRE_MAX_AUTHORS
from deeptutor.services.rag.doc_meta_page_count import SOURCE_PAGES_NAME
from deeptutor.services.rag.linked_kb import raw_dir_allowed

logger = logging.getLogger(__name__)

#: The single OCR value per book. ``excluded`` is admin-only.
OCR_QUEUED = "queued"
OCR_RUNNING = "running"
OCR_FAILED = "failed"
OCR_PARTIAL = "partial"
OCR_DONE = "done"
OCR_EXCLUDED = "excluded"
OCR_STATES: tuple[str, ...] = (
    OCR_QUEUED,
    OCR_RUNNING,
    OCR_FAILED,
    OCR_PARTIAL,
    OCR_DONE,
    OCR_EXCLUDED,
)

#: Library kinds that are never a shared book library. Everything else connected
#: (Obsidian, linked, LightRAG Server/IMA/WeKnora, Kiwix, MarginNote) is a pointer too;
#: ``is_connected_kb`` covers the whole family.
INTERNAL_LIBRARY_TYPES = frozenset({SUBAGENT_KB_TYPE})

SORT_LIBRARY = "library"
SORT_TITLE = "title"
SORT_RECENT = "recent"
SORT_RELEVANCE = "relevance"
SORTS: tuple[str, ...] = (SORT_LIBRARY, SORT_TITLE, SORT_RECENT, SORT_RELEVANCE)

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

_SHA_RE = re.compile(r"[0-9a-f]{64}")
_DIGITS_RE = re.compile(r"[0-9x]{9,17}")
_MAX_CACHED_DOC_META = 64
_MAX_CACHED_PAGE_COUNTS = 512


class UnknownLibrary(LookupError):
    """A requested library reference is unknown or not visible to the caller.

    One exception for both cases on purpose: the HTTP layer answers 404 with a
    single wording, so a caller cannot tell an existing-but-forbidden library
    from a missing one.
    """


@dataclass(frozen=True, slots=True)
class LibraryRow:
    """One library in the response, with the counts the library tabs need."""

    kb_id: str
    name: str
    source: str
    read_only: bool
    available: bool
    base_dir: Path
    queue_key: str = ""
    book_count: int = 0
    ocr_counts: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BookItem:
    """One book as the catalogue sees it.

    ``sha256`` is the digest either side already recorded; the response exposes
    it as a book field (never as a path), so the page can join the queue row.
    """

    book_id: str
    kb_id: str
    kb_name: str
    kb_source: str
    document_key: str | None
    file_name: str
    title: str
    display_label: str | None
    subtitle: str | None
    authors: tuple[str, ...]
    authors_et_al: bool
    translators: tuple[str, ...]
    edition: str | None
    year: int | str | None
    publisher: str | None
    isbn: str | None
    kind: str
    language: str | None
    discipline: str
    size: int | None
    modified: float | None
    page_count: int | None
    has_text_layer: bool | None
    ocr_state: str
    gap_pages: tuple[int, ...]
    ocr_updated_at: float | None
    ocr_error: str | None
    ocr_attempts: int | None
    indexed: bool | None
    sha256: str = ""
    # Search projections, computed once per item.
    norm_title: str = ""
    norm_title_fields: str = ""
    norm_people: str = ""
    norm_file: str = ""
    isbn_key: str = ""


@dataclass(frozen=True, slots=True)
class CatalogRequest:
    """The validated query parameters of one catalogue request."""

    search: str = ""
    kb_ids: tuple[str, ...] = ()
    disciplines: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    ocr_states: tuple[str, ...] = ()
    sort: str = ""
    offset: int = 0
    limit: int = DEFAULT_LIMIT


@dataclass(frozen=True, slots=True)
class CatalogResult:
    """The assembled response, before role-based redaction at the API edge."""

    total: int
    offset: int
    limit: int
    items: tuple[BookItem, ...]
    libraries: tuple[LibraryRow, ...]
    disciplines: tuple[tuple[str, int], ...]


class CatalogText:
    """Normalisation used by search and by the deterministic tie-breaks."""

    @staticmethod
    def normalize(value: Any) -> str:
        """NFKC + casefold, then one space between words (CJK stays substring-searchable)."""
        text = unicodedata.normalize("NFKC", str(value or "")).casefold()
        return " ".join(text.split())

    @classmethod
    def terms(cls, query: str | None) -> tuple[str, ...]:
        normalized = cls.normalize(query)
        return tuple(part for part in normalized.split(" ") if part)

    @classmethod
    def isbn_key(cls, value: Any) -> str:
        """An ISBN-13 when *value* is a valid ISBN-10/13, else ``""``."""
        if not value:
            return ""
        normalized = normalize_isbn(str(value))
        return normalized or ""

    @staticmethod
    def looks_like_isbn(term: str) -> bool:
        """A long digit/``X`` run is treated as an ISBN and matched exactly only."""
        digits = term.replace("-", "").replace(" ", "")
        return bool(_DIGITS_RE.fullmatch(digits))


class CatalogSearch:
    """Deterministic metadata search; no model, no FTS, no body text."""

    ISBN = 100
    TITLE_EXACT = 80
    TITLE_PREFIX = 60
    TITLE_CONTAINS = 40
    PERSON = 20
    FILE_NAME = 10

    @classmethod
    def score(cls, item: BookItem, terms: Sequence[str]) -> int:
        """Sum of per-term weights; every term must hit something (AND)."""
        total = 0
        for term in terms:
            weight = cls._term_score(item, term)
            if weight <= 0:
                return 0
            total += weight
        return total

    @classmethod
    def _term_score(cls, item: BookItem, term: str) -> int:
        if CatalogText.looks_like_isbn(term):
            key = CatalogText.isbn_key(term)
            return cls.ISBN if key and key == item.isbn_key else 0
        if term in item.norm_title_fields:
            if term == item.norm_title:
                return cls.TITLE_EXACT
            if item.norm_title.startswith(term):
                return cls.TITLE_PREFIX
            return cls.TITLE_CONTAINS
        if item.norm_people and term in item.norm_people:
            return cls.PERSON
        if item.norm_file and term in item.norm_file:
            return cls.FILE_NAME
        return 0


class DocMetaStore:
    """Process-wide cache over each KB's parsed ``doc_meta.json``.

    Invalidated by ``(mtime_ns, inode)`` — the publish path writes atomically —
    so a re-published file is picked up on the next request while an unchanged
    file is parsed once. Bounded like the course-draft index cache.
    """

    _CACHE: ClassVar[OrderedDict[str, tuple[tuple[int, int] | None, dict[str, dict[str, Any]]]]] = (
        OrderedDict()
    )
    _LOCK: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def entries(cls, kb_dir: Path) -> dict[str, dict[str, Any]]:
        path = Path(kb_dir) / "doc_meta.json"
        try:
            info = path.stat()
            stamp: tuple[int, int] | None = (info.st_mtime_ns, info.st_ino)
        except OSError:
            stamp = None
        key = str(path)
        with cls._LOCK:
            cached = cls._CACHE.get(key)
            if cached is not None and cached[0] == stamp:
                cls._CACHE.move_to_end(key)
                return cached[1]
        parsed: dict[str, dict[str, Any]] = {}
        if stamp is not None:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if isinstance(data, dict):
                parsed = {
                    str(name): entry for name, entry in data.items() if isinstance(entry, dict)
                }
        with cls._LOCK:
            cls._CACHE[key] = (stamp, parsed)
            cls._CACHE.move_to_end(key)
            while len(cls._CACHE) > _MAX_CACHED_DOC_META:
                cls._CACHE.popitem(last=False)
        return parsed

    @classmethod
    def reset_for_tests(cls) -> None:
        with cls._LOCK:
            cls._CACHE.clear()


def active_index_dir(kb_dir: Path) -> Path | None:
    """The newest ready flat index version of a library."""
    from deeptutor.services.rag.index_versioning import list_kb_versions

    for entry in list_kb_versions(kb_dir):
        if entry.get("layout") == "flat" and entry.get("ready"):
            return Path(str(entry["storage_path"]))
    return None


class RecordedHashes:
    """``{raw name: sha256}`` from records only — never a streamed hash.

    Mirrors sources 1–3 of
    :func:`deeptutor.services.ocr_incremental.kb_hashes.kb_content_hashes`
    (``metadata.json`` ``file_hashes``, the active index's parse signatures,
    completed ``.indexing-run.json`` entries) and deliberately omits its source
    4, which reads and hashes raw bytes. A request may not do that.
    """

    @classmethod
    def of(cls, kb_dir: Path) -> dict[str, str]:
        kb_dir = Path(kb_dir)
        meta = cls._json(kb_dir / "metadata.json").get("file_hashes")
        run_docs = cls._json(kb_dir / ".indexing-run.json").get("documents")
        completed = {
            str(name): value.get("source_hash")
            for name, value in (run_docs.items() if isinstance(run_docs, dict) else ())
            if isinstance(value, dict) and value.get("status") == "completed"
        }
        sources: list[dict[str, Any]] = [
            meta if isinstance(meta, dict) else {},
            cls._active_signatures(kb_dir),
            completed,
        ]
        out: dict[str, str] = {}
        for source in sources:
            for name, value in source.items():
                if name in out or not cls._safe_name(name):
                    continue
                sha = cls._sha(value)
                if sha:
                    out[str(name)] = sha
        return out

    @classmethod
    def _active_signatures(cls, kb_dir: Path) -> dict[str, str]:
        """``raw name -> source_digest`` of the newest ready flat index version."""
        try:
            from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
                read_parse_signatures,
            )

            storage_dir = active_index_dir(kb_dir)
            if storage_dir is not None:
                records = read_parse_signatures(storage_dir)
                return {
                    str(key): str(value.get("source_digest") or "")
                    for key, value in records.items()
                }
        except Exception:  # noqa: BLE001 - a broken version store only removes this source
            logger.warning("kb_catalog: could not read the parse signatures of %s", kb_dir.name)
        return {}

    @staticmethod
    def _json(path: Path) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _safe_name(name: Any) -> bool:
        """A relative POSIX raw key: a plain file name or a nested folder path.

        Folder uploads key ``file_hashes`` and parse signatures by their
        raw-relative path (``folder/book.pdf``), so separators are legitimate.
        Absolute paths and ``.``/``..`` segments are not.
        """
        if not isinstance(name, str) or not name or name.startswith("/"):
            return False
        if "\\" in name or "\x00" in name:
            return False
        return all(part not in ("", ".", "..") for part in name.split("/"))

    @staticmethod
    def _sha(value: Any) -> str:
        return value if isinstance(value, str) and _SHA_RE.fullmatch(value) else ""


class QueueKeys:
    """The incremental queue key of one library (same rule as the OCR routes).

    Admin libraries keep the bare name; every other library is namespaced by the
    caller and its base directory, so equal names in different scopes never
    share a queue. Kept in lockstep with
    :func:`deeptutor.api.routers.ocr_queue.resolve_queue_scope`.
    """

    @classmethod
    def for_library(cls, *, source: str, base_dir: Path, name: str, user_id: str) -> str:
        from deeptutor.access.knowledge import admin_kb_base_dir

        if source == "admin" and cls._same_dir(base_dir, admin_kb_base_dir()):
            return name
        digest = hashlib.sha256(str(base_dir).encode("utf-8")).hexdigest()[:8]
        return f"u/{user_id}/{digest}/{name}"

    @staticmethod
    def _same_dir(left: Path, right: Path) -> bool:
        try:
            return Path(left).resolve() == Path(right).resolve()
        except OSError:
            return Path(left) == Path(right)


class OcrQueue:
    """One queue snapshot per request, grouped by scope key.

    ``IncrementalQueue.list_files`` re-parses ``queue.json`` on every call, so
    the catalogue reads the whole queue once (``list_files(None)``) and splits
    it in memory instead of re-reading it per library. An unreadable queue
    reads as empty.
    """

    @classmethod
    def snapshot_all(cls) -> dict[str, list[Any]]:
        try:
            from deeptutor.services.ocr_incremental import service

            rows = service.get_queue().list_files(None)
        except Exception:  # noqa: BLE001 - the catalogue must not fail on queue state
            logger.warning("kb_catalog: could not read the OCR queue")
            return {}
        grouped: dict[str, list[Any]] = {}
        for row in rows:
            grouped.setdefault(str(row.kb_name or ""), []).append(row)
        return grouped

    @classmethod
    def for_scope(cls, queue_key: str) -> list[Any]:
        """The rows of one queue scope for a single-document lookup."""
        try:
            from deeptutor.services.ocr_incremental import service

            return list(service.get_queue().list_files(queue_key))
        except Exception:  # noqa: BLE001 - the catalogue must not fail on queue state
            logger.warning("kb_catalog: could not read the OCR queue")
            return []


class OcrPageCounts:
    """PDF page count from the OCR cache entry of a *recorded* sha.

    ``<state>/work/<sha16>/meta.json`` is written by
    :mod:`deeptutor.services.ocr_incremental.adopt` (and the runner). The path is
    derived from the admin runtime state without creating anything: a GET must
    not write. A library built by the older stock pipeline never went through
    that work directory; its length was already published beside the
    bibliographic record in ``doc_meta.json``'s ``bib.page_count``.
    """

    _CACHE: ClassVar[dict[str, tuple[int, int | None]]] = {}
    _LOCK: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def for_sha(cls, sha: str | None) -> int | None:
        if not sha:
            return None
        path = cls.work_root() / str(sha)[:16] / "meta.json"
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return None
        key = str(path)
        with cls._LOCK:
            cached = cls._CACHE.get(key)
            if cached is not None and cached[0] == stamp:
                return cached[1]
        value: int | None = None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict):
            count = payload.get("page_count")
            if isinstance(count, int) and count >= 0:
                value = count
        with cls._LOCK:
            cls._CACHE[key] = (stamp, value)
            while len(cls._CACHE) > _MAX_CACHED_PAGE_COUNTS:
                first = next(iter(cls._CACHE))
                cls._CACHE.pop(first, None)
        return value

    @classmethod
    def for_book(cls, sha: str | None, bib: Any) -> int | None:
        """The book's length: the OCR work entry first, then the published record.

        Neither source opens the PDF; a library without either value keeps an
        unknown count (``None``) rather than failing the catalogue request.
        """
        count = cls.for_sha(sha)
        if count is not None:
            return count
        value = bib.get("page_count") if isinstance(bib, dict) else None
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        return None

    @classmethod
    def work_root(cls) -> Path:
        from deeptutor.multi_user.paths import get_admin_path_service

        return get_admin_path_service().get_runtime_state_dir() / "ocr_incremental" / "work"

    @classmethod
    def reset_for_tests(cls) -> None:
        with cls._LOCK:
            cls._CACHE.clear()


class IndexPageLengths:
    """Book lengths recorded by a library's published index, by source digest.

    A library built before ingest published ``bib.page_count`` has its lengths
    only here. ``source_pages.json`` holds one entry per physical page (tens of
    megabytes for a few hundred books) and each repeats its book's length, so
    only the entries of first pages are looked at and nothing is decoded; the
    result is kept until the index is replaced.
    """

    # Field order and separators are those of ``persist_page_catalog``.
    _FIRST_PAGE: ClassVar[re.Pattern[bytes]] = re.compile(
        rb'"source_digest": "([0-9a-f]{64})", (?:"source_schema_version": \d+, )?'
        rb'"page_index": 0,[^{}]*?"page_count": (\d{1,9})\b'
    )
    _CACHE: ClassVar[OrderedDict[str, tuple[tuple[int, int, int], dict[str, int]]]] = OrderedDict()
    _LOCK: ClassVar[threading.Lock] = threading.Lock()

    @classmethod
    def of(cls, kb_dir: Path) -> dict[str, int]:
        try:
            storage_dir = active_index_dir(kb_dir)
            return cls._read(storage_dir / SOURCE_PAGES_NAME) if storage_dir else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            logger.warning("kb_catalog: could not read the page lengths of %s", kb_dir.name)
            return {}

    @classmethod
    def _read(cls, path: Path) -> dict[str, int]:
        key = str(path)
        with path.open("rb") as handle:
            info = os.fstat(handle.fileno())
            stamp = (info.st_mtime_ns, info.st_ino, info.st_size)
            with cls._LOCK:
                cached = cls._CACHE.get(key)
                if cached is not None and cached[0] == stamp:
                    cls._CACHE.move_to_end(key)
                    return cached[1]
            lengths: dict[str, int] = {}
            if info.st_size:
                with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    for digest, count in cls._FIRST_PAGE.findall(data):
                        if int(count) > 0:
                            lengths[digest.decode("ascii")] = int(count)
        with cls._LOCK:
            cls._CACHE[key] = (stamp, lengths)
            cls._CACHE.move_to_end(key)
            while len(cls._CACHE) > _MAX_CACHED_DOC_META:
                cls._CACHE.popitem(last=False)
        return lengths

    @classmethod
    def reset_for_tests(cls) -> None:
        with cls._LOCK:
            cls._CACHE.clear()


class BookCatalog:
    """Assemble one catalogue response for the caller's readable libraries."""

    def __init__(self, *, is_admin: bool, user_id: str, request: CatalogRequest) -> None:
        self.is_admin = bool(is_admin)
        self.user_id = str(user_id or "")
        self.request = request
        self._library_order: dict[str, int] = {}
        self._discipline_cache: dict[str, str] = {}
        self._require_complete_inventory = False

    # ------------------------------------------------------------------ assembly

    def build(self) -> CatalogResult:
        libraries = self._libraries()
        by_id = {library.kb_id: library for library in libraries}
        selected = self._selected_ids(by_id)
        queue_rows = OcrQueue.snapshot_all()
        items_by_library: dict[str, list[BookItem]] = {
            library.kb_id: (
                self._items(library, queue_rows.get(library.queue_key, []))
                if library.available
                else []
            )
            for library in libraries
        }
        libraries = tuple(
            self._with_counts(library, items_by_library[library.kb_id]) for library in libraries
        )

        all_items = [item for library in libraries for item in items_by_library[library.kb_id]]
        scoped = [item for item in all_items if item.kb_id in selected]
        terms = CatalogText.terms(self.request.search)
        matched = [item for item in scoped if not terms or CatalogSearch.score(item, terms) > 0]

        disciplines = self._disciplines(matched)
        filtered = [item for item in matched if self._accepts(item)]
        ordered = self._sorted(filtered, terms)
        total = len(ordered)
        offset = max(0, int(self.request.offset))
        limit = min(MAX_LIMIT, max(1, int(self.request.limit or DEFAULT_LIMIT)))
        return CatalogResult(
            total=total,
            offset=offset,
            limit=limit,
            items=self._with_lengths(ordered[offset : offset + limit], by_id),
            libraries=libraries,
            disciplines=disciplines,
        )

    @staticmethod
    def book_id(kb_id: str, document_key: str) -> str:
        """The stable id a catalogue row carries for one library document."""
        return hashlib.sha256(f"{kb_id}\0{document_key}".encode("utf-8")).hexdigest()[:16]

    def document_locations(self, keys: set[str]) -> dict[str, list[str]]:
        """Exact raw-relative matches across all caller-visible local libraries.

        An unavailable library prevents a uniqueness claim. Queue-only uploads
        do not yet have a document key under raw/.
        """
        self._require_complete_inventory = True
        matches: dict[str, list[str]] = {key: [] for key in keys}
        for library in self._libraries():
            if not library.available:
                raise OSError("Library inventory unavailable")
            excluded = (
                [
                    row
                    for row in OcrQueue.for_scope(library.queue_key)
                    if str(getattr(row, "state", "") or "") == OCR_EXCLUDED
                ]
                if not self.is_admin
                else []
            )
            for key in keys:
                if self._document_key(key) != key:
                    continue
                if not self.is_admin and self._excluded_document(library, key, excluded):
                    continue
                raw = library.base_dir / library.name / "raw"
                try:
                    root = raw.resolve(strict=True)
                    path = (raw / key).resolve(strict=True)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                if not raw_dir_allowed(library.base_dir, raw.parent):
                    continue
                if path.is_relative_to(root) and path.is_file():
                    matches[key].append(library.kb_id)
        return matches

    def find(self, kb_id: str, document_key: str) -> tuple[bool, BookItem | None]:
        """Whether one exact document exists in a visible library, and its row.

        Unlike :meth:`build`, this answers for the whole library rather than a
        page: the OCR delete route needs a definitive "gone" signal that does
        not depend on how much of a large library a browser has loaded. Only
        the named library is resolved, and its documents are never walked.

        The row is the one :meth:`build` lists, and ``None`` when it lists none
        for a document that exists (an upload superseded by a newer one).

        Raises:
            AccessError: 503 when it is undecided whether the caller may read the library.
        """
        library = self._visible_library(kb_id)
        if library is None:
            return False, None
        return self.document(library, document_key, OcrQueue.for_scope(library.queue_key))

    def document(
        self, library: LibraryRow, document_key: str, rows: Sequence[Any]
    ) -> tuple[bool, BookItem | None]:
        """:meth:`find` in a library already known to be visible; ``rows`` are its queue rows."""
        key = self._document_key(document_key)
        if not library.available or key is None:
            return False, None
        if self._raw_document_exists(library, key):
            excluded = [row for row in rows if str(getattr(row, "state", "") or "") == OCR_EXCLUDED]
            if not self.is_admin and self._excluded_document(library, key, excluded):
                return False, None
            return True, self._one_item(library, key, rows, uploads=set())
        uploads = {
            self.book_id(library.kb_id, f"upload:{row.file_id}")
            for row in rows
            if str(getattr(row, "state", "") or "") not in {"ingested", OCR_EXCLUDED}
            and self._document_key(str(getattr(row, "name", "") or "")) == key
        }
        if not uploads:
            return False, None
        return True, self._one_item(library, key, rows, uploads=uploads)

    def _one_item(
        self, library: LibraryRow, key: str, rows: Sequence[Any], *, uploads: set[str]
    ) -> BookItem | None:
        """The listed row of document ``key``, or of the newest of ``uploads``."""
        kb_dir = library.base_dir / library.name
        hashes = RecordedHashes.of(kb_dir)
        keys, rows = self._related(key, hashes, rows)
        items, used = self._raw_items(
            library,
            kb_dir,
            DocMetaStore.entries(kb_dir),
            hashes,
            rows,
            documents=self._named_documents(kb_dir / "raw", keys),
        )
        if uploads:
            items = [
                item for item in self._upload_items(library, rows, used) if item.book_id in uploads
            ]
        else:
            items = [item for item in items if item.document_key == key]
        return next(iter(self._with_lengths(items[:1], {library.kb_id: library})), None)

    @classmethod
    def _related(
        cls, key: str, hashes: Mapping[str, str], rows: Sequence[Any]
    ) -> tuple[set[str], list[Any]]:
        """The documents and queue rows that decide which row ``key`` gets.

        A queue row belongs to one document only, the first that matches it by
        content or name, so the others it could belong to count as well.
        For files of one name in several folders with no recorded content, that
        is a guess, and here it can fall on another file than in the listing.
        """

        def named(value: str) -> set[str]:
            return {value, value.rsplit("/", 1)[-1]}

        candidates = [(row, str(row.sha256 or ""), cls._row_names(row)) for row in rows]
        names, shas = named(key), {hashes.get(key, "")} - {""}
        keys: set[str] = set()
        related: set[str] = set()
        while True:
            found = [
                entry
                for entry in candidates
                if str(entry[0].file_id) not in related
                and (entry[1] in shas or not names.isdisjoint(entry[2]))
            ]
            if not found:
                break
            for row, sha, row_names in found:
                related.add(str(row.file_id))
                names |= row_names
                shas |= {sha} - {""}
            keys = {
                name
                for name, sha in hashes.items()
                if sha in shas or not names.isdisjoint(named(name))
            }
            for name in keys:
                names |= named(name)
                shas.add(hashes[name])
        return keys | names, [row for row in rows if str(row.file_id) in related]

    @staticmethod
    def _named_documents(raw: Path, keys: Iterable[str]) -> list[Path]:
        """Those of ``keys`` that :func:`iter_kb_documents` would yield, in its order."""

        def order(parts: tuple[str, ...]) -> list[tuple[int, str]]:
            return [*((1, folder) for folder in parts[:-1]), (0, parts[-1])]

        found: list[tuple[str, ...]] = []
        for key in keys:
            parts = tuple(key.split("/"))
            if any(not part or part.startswith(".") for part in parts):
                continue
            path = raw.joinpath(*parts)
            folders = [raw.joinpath(*parts[:depth]) for depth in range(1, len(parts))]
            if path.is_file() and not any(folder.is_symlink() for folder in folders):
                found.append(parts)
        return [raw.joinpath(*parts) for parts in sorted(found, key=order)]

    def visible_libraries(self, names: set[str]) -> list[LibraryRow]:
        """The visible libraries with one of these names.

        Raises:
            AccessError: 503 when it is undecided whether the caller may read one of them.
        """
        from deeptutor.access.knowledge import list_visible_knowledge_bases

        libraries = [
            self._library(row)
            for row in list_visible_knowledge_bases()
            if str(row.get("name") or "") in names
        ]
        return [library for library in libraries if library is not None]

    def _visible_library(self, kb_id: str) -> LibraryRow | None:
        """The one visible library ``kb_id`` names, or ``None`` for hidden/unknown.

        Takes the id of a catalogue row as well as the one the library list
        uses: for the caller's own library they differ.
        """
        from deeptutor.access.knowledge import list_visible_knowledge_bases
        from deeptutor.services.workspace.knowledge import canonical_kb_id

        wanted = {kb_id, canonical_kb_id(kb_id)}
        names = {value.rsplit(":kb:", 1)[-1] for value in wanted}
        rows = list_visible_knowledge_bases()
        for row in rows:
            if str(row.get("id") or "") in wanted:
                return self._library(row)
        for row in rows:
            if str(row.get("name") or "") in names:
                library = self._library(row)
                if library is not None and library.kb_id in wanted:
                    return library
        return None

    @classmethod
    def _document_key(cls, value: str) -> str | None:
        """A raw-relative POSIX key, or ``None`` when it could not be one."""
        text = str(value or "").replace("\\", "/").strip()
        parts = [part for part in text.split("/") if part not in ("", ".")]
        if (
            not parts
            or text.startswith("/")
            or any(part == ".." or part.startswith(".") for part in parts)
        ):
            return None
        return "/".join(parts)

    @classmethod
    def _raw_document_exists(cls, library: LibraryRow, key: str) -> bool:
        """One ``stat`` for the named raw document, without walking the library."""
        if not raw_dir_allowed(library.base_dir, library.base_dir / library.name):
            return False
        raw = library.base_dir / library.name / "raw"
        try:
            root = raw.resolve(strict=True)
            path = raw.joinpath(*key.split("/")).resolve(strict=True)
            path.relative_to(root)
            return path.is_file()
        except (OSError, RuntimeError, ValueError):
            return False

    @classmethod
    def _excluded_document(cls, library: LibraryRow, key: str, rows: Sequence[Any]) -> bool:
        """Whether an operator-excluded queue row hides this raw document."""
        if not rows:
            return False
        names = {key, key.rsplit("/", 1)[-1]}
        for row in rows:
            for attr in ("name", "duplicate_of", "replaces"):
                value = cls._document_key(str(getattr(row, attr, "") or ""))
                if value and (value in names or value.rsplit("/", 1)[-1] in names):
                    return True
        sha = RecordedHashes.of(library.base_dir / library.name).get(key)
        return bool(sha) and any(str(getattr(row, "sha256", "") or "") == sha for row in rows)

    def _libraries(self) -> list[LibraryRow]:
        from deeptutor.access.knowledge import list_visible_knowledge_bases

        rows = list_visible_knowledge_bases()
        libraries: list[LibraryRow] = []
        seen: set[str] = set()
        for row in rows:
            library = self._library(row)
            if library is None or library.kb_id in seen:
                continue
            seen.add(library.kb_id)
            self._library_order[library.kb_id] = len(libraries)
            libraries.append(library)
        return libraries

    def _library(self, row: dict[str, Any]) -> LibraryRow | None:
        """One visible row as a catalogue library, or ``None`` when it is not one.

        A library that is there but cannot be read is returned as unavailable: left out, or
        shown without books, it would look deleted or empty.

        Raises:
            AccessError: 503 when it is undecided whether the caller may read the library.
        """
        from deeptutor.access.knowledge import manager_for_resource, resolve_kb

        kb_id = str(row.get("id") or "").strip()
        name = str(row.get("name") or "").strip()
        if not kb_id or not name:
            return None
        try:
            resource = resolve_kb(kb_id)
        except (AccessError, ValueError, OSError) as exc:
            status = exc.status_code if isinstance(exc, AccessError) else None
            if self._require_complete_inventory or status == 503:
                raise
            if status in {403, 404}:
                return None
            logger.warning("kb_catalog: could not open %s: %s", kb_id, type(exc).__name__)
            return self._unopened(row, kb_id, name)
        available = row.get("available") is not False
        try:
            entry = manager_for_resource(resource).get_kb_entry(resource.name)
        except Exception:  # noqa: BLE001 - one broken registry must not hide the other libraries
            if self._require_complete_inventory:
                raise
            logger.warning("kb_catalog: could not read the entry of %s", resource.id)
            entry, available = None, False
        kb_type = str((entry or {}).get("type") or "").strip()
        if kb_type in INTERNAL_LIBRARY_TYPES or is_connected_kb(entry):
            return None
        base_dir = Path(resource.base_dir)
        return LibraryRow(
            kb_id=resource.id,
            name=resource.name,
            # The page groups by this field: anything not the caller's own is shared.
            source="admin" if resource.assigned else resource.source,
            # The listing knows whether the caller may write; resolving for reading
            # calls every shared library read-only, even to an administrator.
            read_only=bool(row.get("read_only", resource.read_only)),
            available=available and self._can_be_listed(base_dir / resource.name),
            base_dir=base_dir,
            queue_key=QueueKeys.for_library(
                source=resource.source,
                base_dir=base_dir,
                name=resource.name,
                user_id=self.user_id,
            ),
        )

    def _unopened(self, row: dict[str, Any], kb_id: str, name: str) -> LibraryRow:
        """The unavailable library of a row that could not be resolved."""
        from deeptutor.services.workspace.context import current_workspace_id
        from deeptutor.services.workspace.knowledge import qualified_kb_id

        if kb_id.startswith("user:kb:"):
            # The id it has when it can be read, so that a page keeps its selection.
            own = qualified_kb_id(name, current_workspace_id()).removeprefix("account:")
            kb_id = f"account:{self.user_id}:{own}"
        return LibraryRow(
            kb_id=kb_id,
            name=name,
            source="admin" if row.get("assigned") else str(row.get("source") or "user"),
            read_only=bool(row.get("read_only", True)),
            available=False,
            base_dir=Path(),
        )

    @staticmethod
    def _can_be_listed(kb_dir: Path) -> bool:
        """Whether the folder is there and its documents can be listed.

        Walking an unreadable folder yields nothing, as an empty one does.
        """
        try:
            if not kb_dir.is_dir():
                return False
            os.scandir(kb_dir / "raw").close()
        except FileNotFoundError:
            return True  # Nothing was added yet.
        except OSError:
            return False
        return True

    def _selected_ids(self, by_id: dict[str, LibraryRow]) -> set[str]:
        """The library ids a request is scoped to; 404 for unknown and invisible alike."""
        requested = tuple(str(value or "").strip() for value in self.request.kb_ids if value)
        if not requested:
            return set(by_id)
        from deeptutor.services.workspace.knowledge import canonical_kb_id

        prefix = "admin" if self.is_admin else "user"
        aliases = {
            f"{prefix}:kb:{library.name}": library.kb_id
            for library in by_id.values()
            if (self.is_admin and library.source == "admin")
            or (not self.is_admin and library.source == "user")
        }
        selected: set[str] = set()
        for value in requested:
            try:
                canonical = canonical_kb_id(value)
            except ValueError:
                raise UnknownLibrary(value) from None
            canonical = aliases.get(canonical, canonical)
            if canonical not in by_id:
                raise UnknownLibrary(value)
            selected.add(canonical)
        return selected

    @staticmethod
    def _with_lengths(
        items: Sequence[BookItem], libraries: Mapping[str, LibraryRow]
    ) -> tuple[BookItem, ...]:
        """Fill the lengths no record holds from the index the books are read from."""

        def unknown(item: BookItem) -> bool:
            return item.page_count is None and bool(item.document_key and item.sha256)

        lengths = {
            kb_id: IndexPageLengths.of(libraries[kb_id].base_dir / libraries[kb_id].name)
            for kb_id in {item.kb_id for item in items if unknown(item)}
        }
        return tuple(
            replace(item, page_count=lengths[item.kb_id].get(item.sha256))
            if unknown(item)
            else item
            for item in items
        )

    @staticmethod
    def _with_counts(library: LibraryRow, items: Iterable[BookItem]) -> LibraryRow:
        """Library tab counts. ``excluded`` files are operator-rejected, not books."""
        counts = {
            state: 0 for state in (OCR_QUEUED, OCR_RUNNING, OCR_FAILED, OCR_PARTIAL, OCR_DONE)
        }
        books = 0
        for item in items:
            if item.ocr_state == OCR_EXCLUDED:
                continue
            books += 1
            counts[item.ocr_state] = counts.get(item.ocr_state, 0) + 1
        return replace(library, book_count=books, ocr_counts=counts)

    def _accepts(self, item: BookItem) -> bool:
        if self.request.disciplines and item.discipline not in self.request.disciplines:
            return False
        if self.request.kinds and item.kind not in self.request.kinds:
            return False
        return not (self.request.ocr_states and item.ocr_state not in self.request.ocr_states)

    def _sorted(self, items: list[BookItem], terms: Sequence[str]) -> list[BookItem]:
        sort = self.request.sort or (SORT_RELEVANCE if terms else SORT_LIBRARY)
        if sort == SORT_RELEVANCE and not terms:
            sort = SORT_LIBRARY
        if sort == SORT_RELEVANCE:
            return sorted(
                items,
                key=lambda item: (
                    -CatalogSearch.score(item, terms),
                    self._library_order.get(item.kb_id, 0),
                    item.norm_title or CatalogText.normalize(item.title),
                ),
            )
        if sort == SORT_TITLE:
            return sorted(
                items,
                key=lambda item: (
                    item.norm_title or CatalogText.normalize(item.title),
                    self._library_order.get(item.kb_id, 0),
                ),
            )
        if sort == SORT_RECENT:
            return sorted(
                items,
                key=lambda item: (
                    -(item.modified or 0.0),
                    self._library_order.get(item.kb_id, 0),
                    item.norm_title or CatalogText.normalize(item.title),
                ),
            )
        return sorted(
            items,
            key=lambda item: (
                self._library_order.get(item.kb_id, 0),
                item.norm_title or CatalogText.normalize(item.title),
            ),
        )

    @staticmethod
    def _disciplines(items: Iterable[BookItem]) -> tuple[tuple[str, int], ...]:
        counts: dict[str, int] = {}
        for item in items:
            if item.ocr_state == OCR_EXCLUDED:
                continue
            counts[item.discipline] = counts.get(item.discipline, 0) + 1
        from deeptutor.learning.course_models import CourseVocabulary

        order = [value for value in CourseVocabulary.DISCIPLINES if value != "other"]
        order.append("unknown")
        result = [(value, counts[value]) for value in order if counts.get(value)]
        result += [(value, count) for value, count in sorted(counts.items()) if value not in order]
        return tuple(result)

    # ------------------------------------------------------------------ one library

    def _items(self, library: LibraryRow, rows: Sequence[Any]) -> list[BookItem]:
        kb_dir = library.base_dir / library.name
        if not kb_dir.is_dir():
            return []
        entries = DocMetaStore.entries(kb_dir)
        hashes = RecordedHashes.of(kb_dir)
        items, used = self._raw_items(library, kb_dir, entries, hashes, rows)
        items.extend(self._upload_items(library, rows, used))
        return items

    def _raw_items(
        self,
        library: LibraryRow,
        kb_dir: Path,
        entries: dict[str, dict[str, Any]],
        hashes: dict[str, str],
        rows: Sequence[Any],
        *,
        documents: Iterable[Path] | None = None,
    ) -> tuple[list[BookItem], set[str]]:
        """The rows of ``documents`` (default: all of them) and the queue rows they took."""
        raw = kb_dir / "raw"
        if not raw.is_dir() or not raw_dir_allowed(library.base_dir, kb_dir):
            return [], set()
        by_sha = self._rows_by_sha(rows)
        by_name = self._rows_by_name(rows)
        excluded_sha, excluded_name = self._excluded_rows(rows)
        known = set(hashes.values())
        items: list[BookItem] = []
        used: set[str] = set()
        for path in iter_kb_documents(raw) if documents is None else documents:
            try:
                info = path.stat()
            except OSError:
                continue
            key = path.relative_to(raw).as_posix()
            entry = entries.get(key) or {}
            sha = hashes.get(key) or ""
            excluded = excluded_sha.get(sha) if sha else None
            if excluded is None:
                excluded = excluded_name.get(key) or excluded_name.get(path.name)
            if excluded is not None:
                # An excluded document (e.g. a ``.compare.pdf`` whose original is present) is a
                # row the operator decided not to ingest, so it must not fall
                # through to ``done`` just because the file is still on disk.
                used.add(str(excluded.file_id))
                if not self.is_admin:
                    continue
                row = excluded
            else:
                row = by_sha.get(sha) if sha else None
                if row is None:
                    row = by_name.get(key) or by_name.get(path.name)
                if row is not None:
                    if str(row.file_id) in used:
                        row = None
                    else:
                        used.add(str(row.file_id))
            recorded = sha or (str(row.sha256 or "") if row is not None else "")
            items.append(
                self._item(
                    library,
                    document_key=key,
                    upload_id="",
                    file_name=path.name,
                    size=int(info.st_size),
                    modified=float(info.st_mtime),
                    entry=entry,
                    sha=recorded,
                    row=row,
                    known=known,
                )
            )
        return items, used

    def _upload_items(
        self, library: LibraryRow, rows: Sequence[Any], used: set[str]
    ) -> list[BookItem]:
        """Queue rows not yet in ``raw/`` are books too (queued/running/failed)."""
        latest: dict[str, Any] = {}
        for row in rows:
            if str(row.file_id) in used:
                continue
            sha = str(row.sha256 or "")
            current = latest.get(sha)
            if current is None or float(row.updated_at) > float(current.updated_at):
                latest[sha] = row
        items: list[BookItem] = []
        for row in sorted(latest.values(), key=lambda item: float(item.updated_at), reverse=True):
            state = str(row.state or "")
            if state == "ingested":
                continue  # the raw document is gone: nothing to show
            if state == "excluded" and not self.is_admin:
                continue
            name = str(row.name or "").strip()
            file_name = Path(name).name if name else "upload.pdf"
            items.append(
                self._item(
                    library,
                    document_key=None,
                    upload_id=str(row.file_id),
                    file_name=file_name,
                    size=None,
                    modified=None,
                    entry={},
                    sha=str(row.sha256 or ""),
                    row=row,
                    known=set(),
                )
            )
        return items

    @staticmethod
    def _row_names(row: Any) -> set[str]:
        """The file names a queue row answers to: its own, and those it stands in for."""
        name = str(row.name or "")
        others = (getattr(row, attr, None) for attr in ("duplicate_of", "replaces"))
        values = (name, name.rsplit("/", 1)[-1], *others)
        return {str(value) for value in values if value}

    @staticmethod
    def _rows_by_sha(rows: Sequence[Any]) -> dict[str, Any]:
        """Newest non-excluded row per sha; an excluded row is its own book."""
        out: dict[str, Any] = {}
        for row in rows:
            if str(row.state or "") == OCR_EXCLUDED:
                continue
            sha = str(row.sha256 or "")
            if not sha:
                continue
            current = out.get(sha)
            if current is None or float(row.updated_at) >= float(current.updated_at):
                out[sha] = row
        return out

    @staticmethod
    def _rows_by_name(rows: Sequence[Any]) -> dict[str, Any]:
        """Fallback match: ``duplicate_of`` / ``replaces`` / uploaded name (newest wins)."""
        out: dict[str, Any] = {}
        for row in sorted(rows, key=lambda item: float(item.updated_at)):
            if str(row.state or "") == OCR_EXCLUDED:
                continue
            for name in BookCatalog._row_names(row):
                out[name] = row
        return out

    @staticmethod
    def _excluded_rows(rows: Sequence[Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        """The operator-excluded rows, indexed by sha and by file name.

        Kept apart from :meth:`_rows_by_sha` / :meth:`_rows_by_name` because an
        excluded row is not a fallback state: it wins over any other row that
        matches the same raw file, and it hides that file from non-admins.
        """
        by_sha: dict[str, Any] = {}
        by_name: dict[str, Any] = {}
        for row in sorted(rows, key=lambda item: float(item.updated_at)):
            if str(row.state or "") != OCR_EXCLUDED:
                continue
            sha = str(row.sha256 or "")
            if sha:
                by_sha[sha] = row
            for name in BookCatalog._row_names(row):
                by_name[name] = row
        return by_sha, by_name

    # ------------------------------------------------------------------ one book

    def _item(
        self,
        library: LibraryRow,
        *,
        document_key: str | None,
        upload_id: str,
        file_name: str,
        size: int | None,
        modified: float | None,
        entry: dict[str, Any],
        sha: str,
        row: Any,
        known: set[str],
    ) -> BookItem:
        bib = entry.get("bib") if isinstance(entry.get("bib"), dict) else {}
        title, display_label, subtitle, edition = self._title(bib, file_name)
        # A version phrase stays searchable whether it still lives on the subtitle (old data) or
        # has already moved to the edition (new data).
        edition_search = (
            SubtitleEdition.search_text(bib.get("subtitle"), edition)
            if (bib.get("kind") or "book") != "paper"
            else None
        )
        authors, authors_et_al = self._authors(bib)
        translators = self._names(bib.get("translators"))
        kind = self._text(bib.get("kind")) or "unknown"
        isbn = self._text(bib.get("isbn"))
        state, gaps, updated_at, error, attempts = self._ocr(row, entry)
        indexed = self._indexed(row, sha, known)
        identity = document_key if document_key is not None else f"upload:{upload_id}"
        book_id = self.book_id(library.kb_id, identity)
        return BookItem(
            book_id=book_id,
            kb_id=library.kb_id,
            kb_name=library.name,
            kb_source=library.source,
            document_key=document_key,
            file_name=file_name,
            title=title,
            display_label=display_label,
            subtitle=subtitle,
            authors=tuple(authors),
            authors_et_al=authors_et_al,
            translators=tuple(translators),
            edition=edition,
            year=self._scalar(bib.get("year")),
            publisher=self._text(bib.get("publisher")),
            isbn=isbn,
            kind=kind,
            language=self._text(bib.get("language")),
            discipline=self._discipline(bib.get("discipline")),
            size=size,
            modified=modified,
            page_count=OcrPageCounts.for_book(sha, bib),
            has_text_layer=(
                bib.get("has_text_layer") if isinstance(bib.get("has_text_layer"), bool) else None
            ),
            ocr_state=state,
            gap_pages=tuple(gaps),
            ocr_updated_at=updated_at,
            ocr_error=error,
            ocr_attempts=attempts,
            indexed=indexed,
            sha256=sha,
            norm_title=CatalogText.normalize(title),
            norm_title_fields=CatalogText.normalize(
                " ".join(part for part in (display_label, title, subtitle, edition_search) if part)
            ),
            norm_people=CatalogText.normalize(" ".join((*authors, *translators))),
            norm_file=CatalogText.normalize(file_name),
            isbn_key=CatalogText.isbn_key(isbn),
        )

    def _title(
        self, bib: dict[str, Any], file_name: str
    ) -> tuple[str, str | None, str | None, str | None]:
        """Title, label, subtitle and edition; an edition-only subtitle moves into ``edition``."""
        display_label = self._text(bib.get("display_label"))
        raw_subtitle = self._text(bib.get("subtitle"))
        subtitle, edition = raw_subtitle, self._text(bib.get("edition"))
        if (bib.get("kind") or "book") != "paper":
            subtitle, edition = SubtitleEdition.resolve(raw_subtitle, edition)
            if raw_subtitle and subtitle is None:
                display_label = SubtitleEdition.display_label_without(display_label, raw_subtitle)
        title = self._text(bib.get("title")) or display_label
        if not title:
            try:
                cleaned = clean_filename(file_name) or {}
            except Exception:  # noqa: BLE001 - a strange file name must not hide the book
                cleaned = {}
            title = self._text(cleaned.get("title"))
            # Another file of the same name was stored first.
            number = re.search(r" \([2-9]\d?\)$", Path(file_name).stem)
            if title and number and not title.endswith(number[0]):
                title += number[0]
        return title or file_name, display_label, subtitle, edition

    @staticmethod
    def _authors(bib: dict[str, Any]) -> tuple[list[str], bool]:
        if bib.get("kind") in NO_AUTHOR_KINDS:
            return [], False
        names = BookCatalog._names(bib.get("authors"))
        et_al = bool(bib.get("authors_et_al")) or len(names) > WIRE_MAX_AUTHORS
        return names[:WIRE_MAX_AUTHORS], et_al

    @staticmethod
    def _names(value: Any) -> list[str]:
        """Names only: bib entries may be strings or ``{"name": ...}`` objects."""
        if isinstance(value, str):
            text = value.strip()
            return [text] if text else []
        if not isinstance(value, list):
            return []
        names: list[str] = []
        for item in value:
            raw = item.get("name") if isinstance(item, dict) else item
            text = str(raw or "").strip()
            if text:
                names.append(text)
        return names

    def _ocr(
        self, row: Any, entry: dict[str, Any]
    ) -> tuple[str, list[int], float | None, str | None, int | None]:
        gaps = self._gap_pages(entry.get("ocr_gap_pages"))
        if row is None:
            return (OCR_PARTIAL if gaps else OCR_DONE), gaps, None, None, None
        state = str(row.state or "")
        if state == OCR_EXCLUDED:
            return (
                OCR_EXCLUDED,
                gaps,
                float(row.updated_at),
                getattr(row, "error", None),
                int(getattr(row, "attempts", 0) or 0),
            )
        if state == "queued":
            merged = OCR_QUEUED
        elif state == "ocr_running":
            merged = OCR_RUNNING
        elif state == "failed_or_manual":
            merged = OCR_FAILED
        else:
            merged = (
                OCR_PARTIAL
                if (getattr(row, "has_gaps", False) or getattr(row, "gap_pages", None) or gaps)
                else OCR_DONE
            )
        gaps = self._gap_pages(getattr(row, "gap_pages", None)) or gaps
        return (
            merged,
            gaps,
            float(row.updated_at),
            getattr(row, "error", None),
            int(getattr(row, "attempts", 0) or 0),
        )

    @staticmethod
    def _gap_pages(value: Any) -> list[int]:
        if not isinstance(value, list):
            return []
        out: list[int] = []
        for page in value:
            if isinstance(page, int) and page >= 0:
                out.append(page)
        return sorted(set(out))

    @staticmethod
    def _indexed(row: Any, sha: str, known: set[str]) -> bool | None:
        """``True`` recorded, ``False`` when the KB has records that omit it, else ``None``."""
        if row is not None and str(row.state or "") != "ingested":
            return False
        if sha and sha in known:
            return True
        return False if known else None

    def _discipline(self, value: Any) -> str:
        key = str(value or "")
        cached = self._discipline_cache.get(key)
        if cached is not None:
            return cached
        from deeptutor.learning.course_draft import CandidateMatcher

        resolved = CandidateMatcher.normalize_discipline(value) or "unknown"
        self._discipline_cache[key] = resolved
        return resolved

    @staticmethod
    def _text(value: Any) -> str | None:
        if value is None or value == "" or value == []:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _scalar(value: Any) -> int | str | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value
        return BookCatalog._text(value)


__all__ = [
    "BookCatalog",
    "BookItem",
    "CatalogRequest",
    "CatalogResult",
    "CatalogSearch",
    "CatalogText",
    "DocMetaStore",
    "IndexPageLengths",
    "LibraryRow",
    "OCR_STATES",
    "OcrPageCounts",
    "OcrQueue",
    "QueueKeys",
    "RecordedHashes",
    "SORTS",
    "UnknownLibrary",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
]
