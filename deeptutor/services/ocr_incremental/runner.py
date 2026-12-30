"""Batch runner: engine chain + ingest chain for one dispatched queue batch.

- OCR once per sha256: the merged document is cached in
  ``work_root/<sha16>/`` (``ocr_pages.json``, ``raw/vendor/``, ``meta.json``); a later batch or
  another KB with the same content reuses it without calling an engine.
- Container reuse: when the first engine can run several PDFs at once
  (``run_many``, the Modal engine), every sha of the batch that needs OCR goes into one
  ``ocr_serving`` invocation; the rest of the chain then runs per document.
- Pages no engine could read stay in the document as empty ``manual`` pages; the file
  is ingested and its gaps are registered in the :class:`~.review.ReviewStore`.
- The merged document must pass the server-side gate before it is cached (no partial
  acceptance: a failing document is not cached and every file of it reports the error).
- The KB target of a file is the queue record's own ``base_dir`` / ``kb_ref`` (workspace
  aware); records without them (tests, old rows) use ``kb_base`` / ``kb_name``.

Stock-built KBs, with no engine call where none is needed:

- Pass 0b(a), after pass 0 (the translation decision): a file whose sha256 is already a document of its target
  KB (``kb_hashes.kb_content_hashes``) only gets its refs merged into that document's doc_meta
  entry; outcome ``None``, ``pop_details()[file_id]["duplicate_of"]`` names the document.
  Content in ANOTHER KB is not a duplicate.
- Pass 0b(b): with ``parse_cache_root`` / ``cache_signature``, a ready parse-cache entry of the
  sha under the active signature is ingested as it is (``import_cache`` -> ``already_exists``).
- Before OCR, complete paid books left in ``.work`` are adopted (``adopt.adopt_books``).
- A complete first-engine result is published per sha as soon as it is known
  (``run_many(..., on_result=...)``), and every complete one before a stop is raised.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import concurrent.futures
from contextlib import contextmanager, nullcontext
from contextvars import copy_context
import copy
import fcntl
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Callable, Iterator, Sequence
import uuid

from .engines import (
    MANUAL,
    OVIS,
    ChainResult,
    ChainStopped,
    EngineResult,
    accepts_on_result,
    is_complete_result,
    route_by_size,
    run_chain,
)
from .ingest import (
    DOC_META_FILENAME,
    IngestJob,
    JobCancelled,
    StepSet,
    ingest_document,
    safe_raw_name,
)
from .merge import atomic_write_json, build_document, validate_server_side, write_vendor_payloads
from .split import page_count
from .steps import CacheEntryRejected, LibraryUnreadable, library_name
from .translations import (
    CANCELLED,
    DEFERRED_PREFIX,
    EXCLUDED_PREFIX,
    Decision,
    Upload,
    decide_batch,
    is_literature_kb,
)

logger = logging.getLogger(__name__)

DEFAULT_ENGINE_VERSION = "ovisocr3"
#: leftovers of an interrupted publish or retry swap: ``.<sha16>.old-<hex>``, ``.retry-``, ``.tmp-``
_SWAP_RE = re.compile(r"\.([0-9a-f]{16})\.(old|retry|tmp)-[0-9a-f]+")


def _sha16(sha256: str) -> str:
    return str(sha256)[:16]


def kb_identity(kb_base: Path, kb_id: str) -> str:
    """The KB's creation stamp (``kb_config.json`` ``created_at``); ``""`` when unknown.  Review
    entries carry it, so a deleted and recreated KB of the same name does not inherit them."""
    try:
        from deeptutor.services.rag.doc_weights import kb_config_entry

        return str(kb_config_entry(Path(kb_base), kb_id).get("created_at") or "")
    except Exception:
        return ""


def archive_files(archive: dict[str, dict]) -> dict[str, dict]:
    """Archive file contents: ``{"engine", "meta", ...vendor objects...}`` (VendorArchive layout).

    A payload without the ``engine`` key gets the engine named by its path; the vendor
    objects themselves are not changed.  A payload naming another engine is left as it is
    (the server-side gate then rejects the document)."""
    from deeptutor.services.rag.tm_blocks.page_elements import VENDOR_RAW_RE

    out: dict[str, dict] = {}
    for rel, payload in archive.items():
        match = VENDOR_RAW_RE.fullmatch(rel) if isinstance(rel, str) else None
        if isinstance(payload, dict) and match is not None and "engine" not in payload:
            payload = {"engine": match.group(2), **payload}
        out[rel] = payload
    return out


def find_parse_cache_entry(
    cache_root: Path,
    sha256: str,
    signature: str,
    *,
    pages: int | None = None,
) -> Path | None:
    """The ready parse-cache entry of ``sha256`` under ``signature`` that holds an
    ``ocr_pages.json`` (the import keys entries by ``sha256[:16]``; the full sha is tried as well).

    The entry's manifest must name this content (``source_sha256`` equal to the full sha) and,
    when it records ``page_count`` and ``pages`` is given, that page count; otherwise it is a miss."""
    from deeptutor.services.parsing.cache import MANIFEST_FILENAME, lookup

    for key in dict.fromkeys((str(sha256)[:16], str(sha256))):
        try:
            entry = lookup(Path(cache_root), key, signature)
        except OSError:
            entry = None
        if entry is None or not (Path(entry) / "ocr_pages.json").is_file():
            continue
        try:
            manifest = json.loads((Path(entry) / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(manifest, dict) or manifest.get("source_sha256") != str(sha256):
            logger.warning(
                "ocr_incremental: parse-cache entry %s names other content; a miss", entry
            )
            continue
        recorded = manifest.get("page_count")
        if pages is not None and isinstance(recorded, int) and recorded != int(pages):
            logger.warning(
                "ocr_incremental: parse-cache entry %s has %s pages, the PDF %s; a miss",
                entry,
                recorded,
                pages,
            )
            continue
        try:
            doc = json.loads((Path(entry) / "ocr_pages.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if ChainResult.is_all_fallback(doc):
            logger.info(
                "ocr_incremental: parse-cache entry %s has only manual fallback pages; a miss",
                entry,
            )
            continue
        return Path(entry)
    return None


class IncrementalBatchRunner:
    def __init__(
        self,
        engines: Sequence[Any],
        *,
        kb_base: Path,
        work_root: Path,
        steps: StepSet,
        review: Any = None,
        engine_version: str | Callable[[], str] | None = None,
        upstream: Callable[[dict], dict] | None = None,
        stop: Callable[[], bool] | None = None,
        source_kind: str = "upload",
        cancelled: Callable[[str], bool] | None = None,
        parse_cache_root: Path | None = None,
        cache_signature: str | Callable[[], str] | None = None,
        engines_reload: Callable[[], Sequence[Any]] | None = None,
        discipline_labeler: Any = None,
        small_max_pages: int = 0,
    ) -> None:
        #: up to this many pages the cloud engines come first (:func:`~.engines.route_by_size`)
        self.small_max_pages = small_max_pages
        #: ``label(raw_name, kb_id, ocr_pages_path) -> (main, fine)`` for a newly imported book
        self.discipline_labeler = discipline_labeler
        #: ``cancelled(file_id)``: the file's KB was deleted during the run (no ingest)
        self._cancelled = cancelled
        #: pass 0b(b): a ready parse-cache entry of the active signature is ingested without OCR
        self.parse_cache_root = Path(parse_cache_root) if parse_cache_root else None
        self._cache_signature = cache_signature
        #: directories adopted at start-up (settings ``adopt_dirs``; ``service.adopt_configured_dirs``)
        self.adopt_dirs: tuple[str, ...] = ()
        self.engines = list(engines)
        #: re-reads the engine chain when a batch starts (``ocr_engines.json`` edited from the
        #: admin panel); the engines of a batch already running are left alone
        self._engines_reload = engines_reload
        self.kb_base = Path(kb_base)
        self.work_root = Path(work_root)
        self.steps = steps
        self.review = review
        self._engine_version = engine_version
        self._upstream = upstream
        self._stop = stop
        self.source_kind = source_kind
        self._details: dict[str, dict] = {}
        self._batch_dirs: list[Path] = []

    # ------------------------------------------------------------------ helpers

    def _stopping(self) -> bool:
        return bool(self._stop is not None and self._stop())

    def _check_stop(self, results: dict[str, str | None] | None = None) -> None:
        if self._stopping():
            from .queue import BatchInterrupted

            raise BatchInterrupted("server is shutting down", results=results)

    def engine_version(self) -> str:
        value = self._engine_version
        if callable(value):
            try:
                value = value()
            except Exception:
                logger.exception("could not resolve the OCR engine version")
                value = None
        return str(value or DEFAULT_ENGINE_VERSION)

    def cache_signature(self) -> str | None:
        """The active parse-cache signature (resolved per call; ``None``: pass 0b(b) is off)."""
        value = self._cache_signature
        if callable(value):
            try:
                value = value()
            except Exception:
                logger.exception("ocr_incremental: could not resolve the parse-cache signature")
                value = None
        return str(value) if value else None

    def parse_cache_entry(
        self,
        sha256: str,
        signature: str | None = None,
        pages: int | None = None,
    ) -> Path | None:
        """Pass 0b(b): see :func:`find_parse_cache_entry` (``None`` when pass 0b(b) is off)."""
        if self.parse_cache_root is None:
            return None
        signature = signature or self.cache_signature()
        if not signature:
            return None
        return find_parse_cache_entry(self.parse_cache_root, sha256, signature, pages=pages)

    def book_dir(self, sha256: str) -> Path:
        return self.work_root / _sha16(sha256)

    def _book_document(self, sha256: str) -> Path | None:
        book = self.book_dir(sha256)
        doc = book / "ocr_pages.json"
        if not doc.is_file():
            return None
        meta = self._meta(sha256)
        if meta.get("sha256") not in (None, sha256):
            raise RuntimeError(f"OCR cache {book.name} belongs to another sha256")
        return doc

    def cached_document(self, sha256: str) -> Path | None:
        doc = self._book_document(sha256)
        if doc is None:
            return None
        if ChainResult.is_all_fallback(self._meta(sha256)):
            return None
        return doc

    def _meta(self, sha256: str) -> dict:
        try:
            data = json.loads((self.book_dir(sha256) / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @contextmanager
    def _sha_lock(self, sha256: str) -> Iterator[None]:
        locks = self.work_root / ".locks"
        locks.mkdir(parents=True, exist_ok=True)
        fd = os.open(locks / f"{_sha16(sha256)}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def pop_details(self) -> dict[str, dict]:
        """Per-file extras of the last ``run_batch`` (``has_gaps``, ``gap_pages``) for the queue record."""
        details, self._details = self._details, {}
        return details

    @staticmethod
    def _gaps(doc: dict) -> list[int]:
        return sorted(
            int(p["page_index"])
            for p in doc.get("pages", [])
            if isinstance(p, dict) and p.get("engine") == MANUAL and not p.get("elements")
        )

    def _upstream_for(self, meta: dict) -> dict | None:
        if self._upstream is None:
            return None
        try:
            return self._upstream(meta)
        except Exception:
            logger.exception("could not build the upstream record")
            return None

    # ------------------------------------------------------------------ OCR

    def _store(self, sha256: str, count: int, chain: ChainResult) -> str | None:
        """Gate the merged document, then publish ``work_root/<sha16>/`` atomically."""
        version = chain.engine_versions.get(OVIS) or self.engine_version()
        doc = build_document(chain.pages, page_count=count, engine_version=version)
        tmp = self.work_root / f".{_sha16(sha256)}.tmp-{uuid.uuid4().hex[:8]}"
        try:
            tmp.mkdir(parents=True)
            write_vendor_payloads(tmp, archive_files(chain.archive))
            issues = validate_server_side(doc, page_count=count, entry_dir=tmp)
            if issues:
                return "server-side gate failed: " + "; ".join(issues[:5])
            atomic_write_json(tmp / "ocr_pages.json", doc)
            versions = dict(chain.engine_versions)
            versions.setdefault(OVIS, version)
            atomic_write_json(
                tmp / "meta.json",
                {
                    "sha256": sha256,
                    "page_count": count,
                    "gap_pages": list(chain.manual_pages),
                    "engine_calls": list(chain.engine_calls),
                    "engine_versions": versions,
                    "page_engines": sorted({str(o.engine) for o in chain.pages.values()}),
                    "alerts": list(chain.alerts),
                    "notices": list(chain.notices),
                },
            )
            final = self.book_dir(sha256)
            if final.exists():  # a stale directory without ocr_pages.json (crash before publish)
                shutil.rmtree(final)
            os.replace(tmp, final)
            tmp = None
            return None
        finally:
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)

    def _ocr(self, sha256: str, source: Path, first: Any = None) -> str | None:
        with self._sha_lock(sha256):
            self._restore_book(sha256)  # never re-OCR (re-pay) after an interrupted swap
            if self.cached_document(sha256) is not None:
                self._ack_saved(getattr(first, "spend_refs", ()) if first is not None else ())
                return None
            count = page_count(source)
            work = self.work_root / ".work" / f"{_sha16(sha256)}-{uuid.uuid4().hex[:8]}"
            pre = {0: first} if first is not None else None
            try:
                chain = self._run_engines(sha256, source, list(range(count)), work, pre)
            except ChainStopped:
                shutil.rmtree(work, ignore_errors=True)
                raise
            for alert in chain.alerts:
                logger.warning("OCR %s: %s", _sha16(sha256), alert)
            for notice in chain.notices:
                logger.warning("OCR %s: %s", _sha16(sha256), notice)
            error = self._store(sha256, count, chain)
            self._cloud_calls(sha256).forget()  # A retry after an error asks the engines again.
            if error is None:
                self._ack_saved(getattr(chain, "spend_refs", ()))
                shutil.rmtree(work, ignore_errors=True)
            return error

    def _run_engines(
        self,
        sha256: str,
        source: Path,
        pages: list[int],
        work: Path,
        precomputed: dict[int, EngineResult] | None = None,
    ) -> ChainResult:
        """The chain for these pages; the caller holds the lock of ``sha256``.

        After a crash or a stop the next run takes over what the cloud engines did, so nothing is
        sent or paid for twice. The caller forgets the calls when it has dealt with the result.
        """
        calls = self._cloud_calls(sha256)
        engines = route_by_size(self.engines, len(pages), self.small_max_pages)
        return run_chain(
            [calls.recorded(engine) for engine in engines],
            source,
            pages,
            work,
            precomputed=precomputed,
            stop=self._stop,
        )

    @property
    def _calls_file(self) -> Path:
        return self.work_root / "engine_calls.sqlite"

    def _cloud_calls(self, sha256: str) -> Any:
        from deeptutor.services.ocr.cloud import CloudCalls

        self.work_root.mkdir(parents=True, exist_ok=True)
        return CloudCalls(self._calls_file, sha256)

    def _ack_saved(self, refs: Sequence[str]) -> None:
        """Paid engine output behind ``refs`` is durably stored (OCR cache or review write-back):
        the engines may clear its ``unsaved`` reconcile reason.  Never raises."""
        refs = list(refs or ())
        if not refs:
            return
        for engine in self.engines:
            mark = getattr(engine, "mark_saved", None)
            if callable(mark):
                try:
                    mark(refs)
                except Exception:
                    logger.exception("ocr_incremental: could not mark paid output saved")

    def _shared_first_engine(self, sources: dict[str, Path]) -> dict[str, Any]:
        """One invocation of the first engine for every sha that starts with it (container reuse)."""
        if not self.engines or len(sources) < 1:
            return {}
        first = self.engines[0]
        run_many = getattr(first, "run_many", None)
        if not callable(run_many) or getattr(first, "run_if", None) is not None:
            return {}
        try:
            sources = {
                sha: source
                for sha, source in sources.items()
                if route_by_size(self.engines, page_count(source), self.small_max_pages)[0] is first
            }
        except Exception:
            logger.exception("the pages of a batch could not be counted; documents run one by one")
            return {}
        if not sources:
            return {}
        shas = list(sources)
        spawned_before = int(getattr(first, "spawned", 0) or 0)
        batch_dir = self.work_root / ".work" / f"batch-{uuid.uuid4().hex[:8]}"
        self._batch_dirs.append(batch_dir)
        maps: list[tuple[Path, list[int]]] = []

        def on_result(index: int, result: EngineResult) -> None:
            # A complete sha is published as soon as its sub-invocation ended
            if 0 <= index < len(shas):
                self._publish_first(shas[index], sources[shas[index]], result)

        try:
            maps = [(sources[s], list(range(page_count(sources[s])))) for s in shas]
            out_dir = batch_dir / f"00-{first.name}"
            if accepts_on_result(run_many):
                results = list(run_many(maps, out_dir, on_result=on_result))
            else:
                results = list(run_many(maps, out_dir))
        except Exception as exc:
            if int(getattr(first, "spawned", 0) or 0) == spawned_before:
                # failed before the first spawn (nothing ran, nothing paid): documents run one by one
                logger.exception(
                    "shared %s invocation failed before it started", getattr(first, "name", "?")
                )
                return {}
            # a paid invocation ran: no second Modal run; the pages go down the chain instead
            logger.exception(
                "shared %s invocation failed after it started", getattr(first, "name", "?")
            )
            results = []
            error = f"{type(exc).__name__} after the shared invocation"
        else:
            error = "no result for this document from the shared invocation"
        out = dict(zip(shas, results))
        # Every complete result is published before anything else (also for an engine without
        # ``on_result``): a stop raised after this point loses no paid book.
        for index, (sha, result) in enumerate(zip(shas, results)):
            if index < len(maps):
                self._publish_first(sha, sources[sha], result, maps[index][1])
        for sha in shas:
            if sha not in out:
                pages = list(range(page_count(sources[sha])))
                out[sha] = EngineResult(first.name, "error", {}, pages, None, error, {})
        return out

    def _publish_first(
        self, sha256: str, source: Path, result: EngineResult, pages: Sequence[int] | None = None
    ) -> bool:
        """Publish a COMPLETE first-engine result of ``sha256`` (status ok, no failed page) through
        ``_store`` (same server-side gate).  No other engine is called; never raises."""
        try:
            page_map = list(pages) if pages is not None else list(range(page_count(source)))
            if not is_complete_result(result, page_map):
                return False
            with self._sha_lock(sha256):
                self._restore_book(sha256)
                if self.cached_document(sha256) is not None:
                    self._ack_saved(getattr(result, "spend_refs", ()))
                    return True
                work = self.work_root / ".work" / f"{_sha16(sha256)}-{uuid.uuid4().hex[:8]}"
                try:
                    # complete: the chain takes the precomputed result and calls no engine
                    chain = run_chain(
                        self.engines, source, page_map, work, precomputed={0: result}, stop=None
                    )
                    error = self._store(sha256, len(page_map), chain)
                finally:
                    shutil.rmtree(work, ignore_errors=True)
            if error is not None:
                logger.warning(
                    "ocr_incremental: complete result of %s not published: %s",
                    _sha16(sha256),
                    error,
                )
                return False
            self._ack_saved(getattr(result, "spend_refs", ()))
            logger.info("ocr_incremental: published %s (%d pages)", _sha16(sha256), len(page_map))
            return True
        except Exception:
            logger.exception("ocr_incremental: publishing the result of %s failed", _sha16(sha256))
            return False

    def cleanup_work(
        self,
        *,
        max_age_s: float = 86400.0,
        complete_keep_s: float = 7 * 86400.0,
        now: float | None = None,
    ) -> list[str]:
        """Remove ``.work`` dirs older than ``max_age_s`` (kept after a failure for inspection).

        A dir holding a complete, gate-passing paid book that is not in the OCR cache yet
        (``adopt.valid_unadopted``) is kept for ``complete_keep_s``; past that it is removed with
        a WARNING."""
        import time as _time

        from deeptutor.services.ocr.cloud import forget_old_calls

        from .adopt import valid_unadopted

        current = _time.time() if now is None else now
        forget_old_calls(self._calls_file, current - complete_keep_s)
        root = self.work_root / ".work"
        removed: list[str] = []
        if not root.is_dir():
            return removed
        for path in sorted(root.iterdir()):
            try:
                age = current - path.stat().st_mtime
            except OSError:
                continue
            if age < max_age_s:
                continue
            unadopted: list[str] = []
            if path.is_dir() and not path.is_symlink():
                try:
                    unadopted = valid_unadopted(path, work_root=self.work_root)
                except Exception as exc:  # unknown: it may hold a paid book, so it is kept
                    logger.warning(
                        "ocr_incremental: keeping .work/%s: could not check it for complete paid books "
                        "(%s: %s)",
                        path.name,
                        type(exc).__name__,
                        exc,
                    )
                    continue
            if unadopted:
                if age < complete_keep_s:
                    continue
                logger.warning(
                    "ocr_incremental: removing .work/%s after %.1f days: it held %d complete paid "
                    "book(s) never adopted (%s)",
                    path.name,
                    age / 86400.0,
                    len(unadopted),
                    ", ".join(s[:16] for s in unadopted),
                )
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed.append(path.name)
        return removed

    # ------------------------------------------------------------------ ingest

    def _target(self, f: Any) -> tuple[str, Path]:
        """``(kb_id, kb_base)`` of a file: the one rule for the translation decision and the ingest job."""
        return getattr(f, "kb_ref", None) or f.kb_name, Path(
            getattr(f, "base_dir", None) or self.kb_base
        )

    def _decide(
        self, pending: Sequence[Any], results: dict[str, str | None] | None = None
    ) -> dict[str, Decision]:
        """Translation decisions for a batch, decided BEFORE any OCR from the PDF text layer (the staged
        PDFs plus the KBs' existing documents).  One KB at a time; stop is checked before the pass
        and between KBs.  A failure keeps the files (fail open)."""
        self._check_stop(results)
        by_kb: dict[tuple[str, str], list[Upload]] = {}
        for f in pending:
            try:
                kb_id, kb_base = self._target(f)
                replaces = None
                if getattr(f, "replaces", None):
                    replaces = safe_raw_name(getattr(f, "replaces_name", None) or "")
                names = tuple(
                    str(r["filename"])
                    for r in (getattr(f, "upload_refs", None) or [])
                    if isinstance(r, dict) and r.get("filename")
                )
                raw_name = safe_raw_name(f.name)
                by_kb.setdefault((str(kb_base), kb_id), []).append(
                    Upload(
                        file_id=f.file_id,
                        kb_base=kb_base,
                        kb_id=kb_id,
                        raw_name=raw_name,
                        sha256=str(f.sha256),
                        source_pdf=Path(f.staged_path),
                        filenames=names or (raw_name,),
                        replaces=replaces,
                    )
                )
            except Exception:
                logger.exception(
                    "could not build the translation record of %s", getattr(f, "file_id", "?")
                )
        out: dict[str, Decision] = {}
        for index, group in enumerate(by_kb.values()):
            if index:
                self._check_stop(results)
            try:
                out.update(decide_batch(group))
            except Exception:
                logger.exception("translation decision failed; the files are kept")
        return out

    def _note_excluded_replacement(self, f: Any, reason: str) -> None:
        """An excluded replacement leaves the old document in place: the review entry says why."""
        replaced = getattr(f, "replaces", None)
        if (
            not replaced
            or self.review is None
            or not hasattr(self.review, "note_replacement_excluded")
        ):
            return
        try:
            self.review.note_replacement_excluded(
                f.kb_name, replaced, reason, replaced_by=f.file_id
            )
        except Exception:
            logger.exception(
                "could not record the exclusion of replacement %s", getattr(f, "file_id", "?")
            )

    @staticmethod
    def _stored_label(kb_base: Path, kb_id: str, raw_name: str) -> tuple[str, str] | None:
        """The entry's existing ``(discipline, fine_discipline)``: a retry, re-index or replacement asks nothing."""
        try:
            from deeptutor.knowledge.document_registry import document_id_for_path

            kb_dir = Path(kb_base) / kb_id
            document_id = document_id_for_path(kb_dir / "metadata.json", raw_name)
            meta = json.loads((kb_dir / DOC_META_FILENAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        except KeyError:
            return None
        entry = meta.get(document_id) if isinstance(meta, dict) else None
        if not isinstance(entry, dict):
            return None
        main = str(entry.get("discipline") or "").strip()
        if not main:
            return None
        return main, str(entry.get("fine_discipline") or "").strip()

    def _label(
        self,
        raw_name: str,
        kb_id: str,
        kb_base: Path,
        doc_path: Path | str | Callable[[], Path | None],
        reuse_name: str | None = None,
    ) -> tuple[str, str]:
        """Main discipline and fine label; an existing label is reused, the model is asked only
        for an unlabelled book. ``("", "")`` without a labeler or on failure.

        A replacement keeps the replaced book's label: ``write_doc_meta`` carries the old
        ``discipline``/``fine_discipline`` over, so asking the model again would spend a request whose
        answer is discarded. ``reuse_name`` is the replaced ``raw_name``.

        ``doc_path`` may be a callable that waits for the OCR result of a book whose import is still
        in progress; it returns ``None`` when that book could not be OCR'd, which leaves it unlabelled.
        """
        stored = self._stored_label(kb_base, kb_id, raw_name)
        if stored is None and reuse_name and reuse_name != raw_name:
            stored = self._stored_label(kb_base, kb_id, reuse_name)
        if stored is not None:
            return stored
        if callable(doc_path):
            try:
                doc_path = doc_path()
            except Exception:
                logger.exception(
                    "discipline label path of %s failed; it stays unlabelled", raw_name
                )
                return "", ""
            if doc_path is None:
                return "", ""
        labeler = self.discipline_labeler
        if labeler is None:
            return "", ""
        try:
            main, fine = labeler.label(raw_name, kb_id, doc_path)
        except Exception:
            logger.exception("discipline label of %s failed; it stays unlabelled", raw_name)
            return "", ""
        return str(main or ""), str(fine or "")

    def _label_for(self, owner: str | None, *book: Any) -> tuple[str, str]:
        """:meth:`_label`, with the model call charged to the account that added the book."""
        from deeptutor.access.account import account_context

        with account_context(owner) if owner else nullcontext():
            return self._label(*book)

    def _label_result(
        self,
        future: concurrent.futures.Future | None,
    ) -> tuple[str, str]:
        """Join the book's label; empty when it is absent, failed, or the batch stops waiting.

        A stop arriving while the model call runs must not hold the batch for the label's full
        timeout (``LABEL_TIMEOUT_S``). The future keeps running in its worker (it cannot be
        interrupted), but the batch stops joining it; ``_run_batch`` shuts the pool down without
        waiting for a stopping batch, so an unlabelled book is imported as before.
        """
        if future is None:
            return "", ""
        try:
            while True:
                try:
                    main, fine = future.result(timeout=0.25)
                    break
                except concurrent.futures.TimeoutError:
                    if self._stopping():
                        future.cancel()  # a still-queued label is dropped; a running one finishes alone
                        logger.info("discipline label of a stopping batch is left running")
                        return "", ""
                    continue
        except Exception:
            logger.exception("discipline label failed; the book stays unlabelled")
            return "", ""
        return str(main or ""), str(fine or "")

    def _label_futures(
        self,
        groups: dict[str, list[Any]],
        results: dict[str, str | None],
        parse_hits: dict[str, Path],
        ocr_errors: dict[str, str | None],
        pool: concurrent.futures.ThreadPoolExecutor | None,
        pending_docs: dict[str, tuple[threading.Event, list[Path | None]]] | None = None,
    ) -> dict[str, concurrent.futures.Future]:
        """Start every needed label before the first ingest; a book's model call then runs while the
        batch's other files are ingested. One future per content (sha): files of the same book share
        one model call, and each job writes the shared label into its own doc_meta entry. A batch that
        is already stopping starts no paid label call; a stop seen between contents starts no more."""
        if pool is None:
            return {}
        if self._stopping():
            return {}
        futures: dict[str, concurrent.futures.Future] = {}
        pending_docs = pending_docs or {}
        for sha, members in groups.items():
            if self._stopping():
                break
            if ocr_errors.get(sha) is not None:
                continue
            parse_entry = parse_hits.get(sha)
            try:
                if parse_entry is not None:
                    doc_path: Path | None = Path(parse_entry) / "ocr_pages.json"
                else:
                    with self._sha_lock(sha):
                        doc_path = self.cached_document(sha)
            except Exception:
                logger.exception("discipline label path of %s failed", _sha16(sha))
                continue
            if doc_path is None and sha in pending_docs:
                ready, holder = pending_docs[sha]
                if not ready.is_set():

                    def document_when_ready(
                        ready: threading.Event = ready,
                        holder: list[Path | None] = holder,
                    ) -> Path | None:
                        ready.wait()
                        return holder[0]

                    doc_path = document_when_ready
                else:
                    doc_path = holder[0]
            if doc_path is None:
                continue
            future: concurrent.futures.Future | None = None
            for f in members:
                if f.file_id in results or self._is_cancelled(f.file_id):
                    continue
                if future is None:
                    try:
                        kb_id, kb_base = self._target(f)
                        reuse_name = (
                            safe_raw_name(f.replaces_name)
                            if getattr(f, "replaces", None) and getattr(f, "replaces_name", None)
                            else None
                        )
                        future = pool.submit(
                            copy_context().run,
                            self._label_for,
                            getattr(f, "owner", None),
                            safe_raw_name(f.name),
                            kb_id,
                            Path(kb_base),
                            Path(doc_path) if not callable(doc_path) else doc_path,
                            reuse_name,
                        )
                    except Exception:
                        logger.exception("could not start the discipline label of %s", f.file_id)
                        continue
                futures[f.file_id] = future
        return futures

    def _job(
        self,
        f: Any,
        sha256: str,
        doc_path: Path,
        gaps: Sequence[int],
        meta: dict,
        tags: Sequence[str] = (),
        translation_tag: bool | None = None,
        label_future: concurrent.futures.Future | None = None,
    ) -> IngestJob:
        kb_id, kb_base = self._target(f)
        replaces_name = getattr(f, "replaces_name", None)
        discipline, fine = self._label_result(label_future)
        replaces_sha = None
        if getattr(f, "replaces", None):
            replaces_name = safe_raw_name(replaces_name or "")  # Never a path outside raw/
            if self.review is not None and hasattr(self.review, "entry"):
                old = self.review.entry(f.kb_name, f.replaces) or {}
                replaces_sha = old.get("sha256")
        return IngestJob(
            kb_id=kb_id,
            kb_base=kb_base,
            raw_name=safe_raw_name(f.name),
            sha256=sha256,
            source_pdf=Path(f.staged_path),
            ocr_pages_path=doc_path,
            tags=list(tags),
            discipline=discipline,
            fine_discipline=fine,
            source_kind=self.source_kind,
            upload_refs=[dict(r) for r in (getattr(f, "upload_refs", None) or [])],
            file_id=f.file_id,
            gap_pages=tuple(int(p) for p in gaps),
            owner=getattr(f, "owner", None),
            owner_role=getattr(f, "owner_role", None),
            owner_username=getattr(f, "owner_username", None),
            replaces=replaces_name if getattr(f, "replaces", None) else None,
            replaces_sha256=replaces_sha,
            kb_key=f.kb_name,
            upstream=self._upstream_for(meta),
            translation_tag=translation_tag,
            in_library=bool(getattr(f, "in_library", False)),
        )

    def _ingest(
        self,
        f: Any,
        sha256: str,
        verdict: Decision | None = None,
        parse_entry: Path | None = None,
        label_future: concurrent.futures.Future | None = None,
    ) -> str | None:
        if parse_entry is not None:
            # pass 0b(b): the parse-cache entry is the document (import_cache: already_exists)
            doc_path = Path(parse_entry) / "ocr_pages.json"
            try:
                doc = json.loads(doc_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                return f"parse-cache entry unreadable: {type(exc).__name__}"
        else:
            with self._sha_lock(sha256):  # a retry may be swapping the book directory
                self._restore_book(sha256)
                doc_path = self._book_document(sha256)
                if doc_path is None:
                    return "OCR result missing from the cache"
                doc = json.loads(doc_path.read_text(encoding="utf-8"))
        gaps = self._gaps(doc if isinstance(doc, dict) else {})
        try:
            tags = verdict.tags if verdict is not None else ()
            # the translation decision owns the tag: only a literature KB has a decision
            kb_id, kb_base = self._target(f)
            decided = verdict is not None and is_literature_kb(kb_base, kb_id)
            job = self._job(
                f,
                sha256,
                doc_path,
                gaps,
                self._meta(sha256),
                tags,
                bool(tags) if decided else None,
                label_future=label_future,
            )
            if parse_entry is not None:
                job.upstream = None  # not this pipeline's OCR: the entry's manifest is left alone
            if self._cancelled is not None:
                job.cancel_check = lambda: self._is_cancelled(f.file_id)
            ingest_document(job, self.steps)
        except JobCancelled:
            return CANCELLED
        except LibraryUnreadable as exc:
            return f"{DEFERRED_PREFIX}{exc}"
        except CacheEntryRejected as exc:
            if parse_entry is not None:
                raise  # the caller fails the row without OCR (pass 0b(b))
            logger.warning(
                "ingest of %s failed: %s: %s", getattr(f, "file_id", "?"), type(exc).__name__, exc
            )
            return f"ingest failed: {type(exc).__name__}: {exc}"
        except Exception as exc:
            logger.warning(
                "ingest of %s failed: %s: %s", getattr(f, "file_id", "?"), type(exc).__name__, exc
            )
            return f"ingest failed: {type(exc).__name__}: {exc}"
        if self._is_cancelled(f.file_id) or (
            self._cancelled is not None and not job.kb_dir.is_dir()
        ):
            return CANCELLED  # deleted mid-ingest: no gaps, the row is dropped as cancelled
        if job.foreign_cache:
            gaps = []  # the KB indexes the kept parse-cache entry, not this OCR result
        self._details[f.file_id] = {"has_gaps": bool(gaps), "gap_pages": list(gaps)}
        if self.review is not None:
            try:
                if gaps:
                    source = job.raw_path if job.raw_path.is_file() else Path(f.staged_path)
                    self.review.add_gaps(
                        f.kb_name,
                        f.file_id,
                        sha256,
                        f.name,
                        str(source),
                        gaps,
                        meta={
                            "kb_id": job.kb_id,
                            "kb_base": str(job.kb_base),
                            "raw_name": job.raw_name,
                            "owner": job.owner,
                            "owner_role": job.owner_role,
                            "owner_username": job.owner_username,
                            "kb_identity": kb_identity(job.kb_base, job.kb_id),
                        },
                    )
                replaced = getattr(f, "replaces", None)
                if replaced:
                    self.review.resolve_replaced(f.kb_name, replaced, replaced_by=f.file_id)
            except Exception:
                logger.exception("could not update the review store for %s", f.file_id)
        return None

    # ------------------------------------------------------------------ public

    def run_batch(self, files: Sequence[Any]) -> dict[str, str | None]:
        self._batch_dirs = []
        if self._engines_reload is not None:
            try:
                self.engines = list(self._engines_reload())
            except Exception:  # noqa: BLE001 - a bad new chain must not stop OCR
                logger.exception(
                    "ocr_incremental: could not reload the engine chain; keeping the previous one"
                )
        files = list(files)
        logger.info(
            "ocr_incremental: batch start: files=%d shas=%d kbs=%d",
            len(files),
            len({str(f.sha256) for f in files}),
            len({str(getattr(f, "kb_ref", None) or getattr(f, "kb_name", "")) for f in files}),
        )
        try:
            results = self._run_batch(files)
        except BaseException as exc:
            logger.info("ocr_incremental: batch end: interrupted (%s)", type(exc).__name__)
            raise
        duplicates = sum(1 for d in self._details.values() if d.get("duplicate_of"))
        logger.info(
            "ocr_incremental: batch end: ingested=%d (duplicates=%d) excluded=%d deferred=%d "
            "cancelled=%d failed=%d",
            sum(1 for v in results.values() if v is None),
            duplicates,
            sum(
                1 for v in results.values() if v is not None and str(v).startswith(EXCLUDED_PREFIX)
            ),
            sum(
                1 for v in results.values() if v is not None and str(v).startswith(DEFERRED_PREFIX)
            ),
            sum(1 for v in results.values() if v == CANCELLED),
            sum(
                1
                for v in results.values()
                if v is not None
                and v != CANCELLED
                and not str(v).startswith((EXCLUDED_PREFIX, DEFERRED_PREFIX))
            ),
        )
        if all(
            v is None or v == CANCELLED or str(v).startswith((EXCLUDED_PREFIX, DEFERRED_PREFIX))
            for v in results.values()
        ):  # excluded, deferred and cancelled files are not failures
            for path in self._batch_dirs:  # Kept only after a failure
                shutil.rmtree(path, ignore_errors=True)
        return results

    def _run_batch(self, files: Sequence[Any]) -> dict[str, str | None]:
        self._details = {}
        results: dict[str, str | None] = {}
        groups: dict[str, list[Any]] = {}
        for f in files:
            groups.setdefault(str(f.sha256), []).append(f)
        # Pass 0 (before any OCR): decide from the PDF text layer.  Excluded against a KB
        # document: terminal now.  Excluded against a same-batch upload: deferred (not OCR'd here).
        verdicts: dict[str, Decision] = {}
        deferred: dict[
            str, tuple[Any, str, str]
        ] = {}  # file_id -> (file, original raw name, reason)
        live = [f for f in files if not self._is_cancelled(f.file_id)]
        for f in live:
            if (reason := self._not_in_library(f)) is not None:
                results[f.file_id] = reason
        live = [f for f in live if f.file_id not in results]
        if live:
            verdicts = self._decide(live, results)
        for f in live:
            verdict = verdicts.get(f.file_id)
            if verdict is None or verdict.action != "excluded":
                continue
            reason = str(verdict.reason or "")
            if verdict.basis != "batch":
                results[f.file_id] = EXCLUDED_PREFIX + reason
                self._note_excluded_replacement(f, reason)
            else:
                deferred[f.file_id] = (f, str(verdict.original or ""), reason)
                results[f.file_id] = DEFERRED_PREFIX + reason
        # Pass 0b(a) (before OCR): content already in the target KB -> only
        # the refs are merged; no OCR, no import, no add_documents, no bib.
        self._pass_duplicates(live, results)
        need: dict[str, Path] = {}
        parse_hits: dict[str, Path] = {}
        signature = self.cache_signature() if self.parse_cache_root is not None else None
        for sha, members in groups.items():
            if self._cancelled is not None and all(self._is_cancelled(f.file_id) for f in members):
                continue  # every file of this content belongs to a deleted KB: no OCR
            if all(f.file_id in results for f in members):
                continue  # excluded or deferred as a translation, or a KB duplicate: no OCR
            try:
                with self._sha_lock(sha):
                    self._restore_book(sha)
                    cached = self.cached_document(sha) is not None
            except RuntimeError as exc:
                for f in members:
                    results.setdefault(f.file_id, str(exc))
                continue
            if not cached:
                source = next(
                    (
                        Path(f.staged_path)
                        for f in members
                        if f.file_id not in results and Path(f.staged_path).is_file()
                    ),
                    None,
                )
                if source is None:
                    for f in members:
                        results.setdefault(f.file_id, "staged PDF is missing")
                    continue
                # Pass 0b(b): a ready parse-cache entry of the active signature -> no OCR
                entry = None
                if signature:
                    try:
                        entry = self.parse_cache_entry(sha, signature, pages=page_count(source))
                    except Exception:
                        logger.exception(
                            "ocr_incremental: parse-cache lookup of %s failed", _sha16(sha)
                        )
                if entry is not None:
                    parse_hits[sha] = entry
                    logger.info("ocr_incremental: parse-cache hit %s: no OCR", _sha16(sha))
                    continue
                need[sha] = source
        self._adopt_orphans(need)
        self._check_stop(results)
        shared = self._shared_first_engine(need)
        # OCR once per sha, then ingest that sha's files right away (per-sha progress). Every
        # label is submitted before the first ingest and waits for its own book's OCR result, so
        # the model calls run concurrently with the other books' OCR and imports. One OCR worker
        # runs one book ahead while the current one is ingested, so a later stop still leaves the
        # books already ingested committed (all-OCR-first lost that progress and delayed the first
        # result).
        ocr_errors: dict[str, str | None] = {}
        need_order = [sha for sha in groups if sha in need]
        doc_ready: dict[str, tuple[threading.Event, list[Path | None]]] = {
            sha: (threading.Event(), [None]) for sha in need_order
        }
        pool = (
            concurrent.futures.ThreadPoolExecutor(
                max_workers=min(4, max(1, len(files))),
                thread_name_prefix="discipline-label",
            )
            if self.discipline_labeler is not None
            else None
        )
        ocr_pool = (
            concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr-ahead")
            if need_order and pool is not None
            else None
        )

        def ocr(sha: str, source: Path, first: Any = None) -> str | None:
            ready = doc_ready.get(sha)
            try:
                error = self._ocr(sha, source, first)
            except ChainStopped:
                if ready is not None:
                    ready[0].set()  # holder stays None: the label starts and returns empty
                from .queue import BatchInterrupted

                raise BatchInterrupted("server is shutting down", results=results) from None
            except Exception as exc:
                logger.exception("OCR of %s failed", _sha16(sha))
                error = f"ocr failed: {type(exc).__name__}: {exc}"
            if ready is not None:
                ready[1][0] = self.cached_document(sha) if error is None else None
                ready[0].set()
            return error

        try:
            label_futures = self._label_futures(
                groups, results, parse_hits, ocr_errors, pool, pending_docs=doc_ready
            )
            ocr_futures: dict[str, concurrent.futures.Future] = {}
            for sha, members in groups.items():
                for f in members:
                    if f.file_id not in results and self._is_cancelled(f.file_id):
                        results[f.file_id] = CANCELLED
                if all(f.file_id in results for f in members):
                    ready = doc_ready.get(sha)
                    if ready is not None:
                        # No OCR will run for this content, so its label future must not wait for
                        # the batch's final ``finally`` to set the event (four such waits fill the
                        # label pool and block a later book's ingest forever). The holder stays
                        # ``None``: the label returns empty without asking the model.
                        ready[0].set()
                    continue
                self._check_stop(results)

                if sha in need:
                    future = ocr_futures.pop(sha, None)
                    ocr_errors[sha] = (
                        future.result()
                        if future is not None
                        else ocr(sha, need[sha], shared.get(sha))
                    )
                # Start the next book's OCR before this book's ingest, so its label can run while
                # the current import is waiting on the worker pool.
                if ocr_pool is not None:
                    for next_sha in need_order:
                        if next_sha in ocr_errors or next_sha in ocr_futures:
                            continue
                        if all(
                            f.file_id in results or self._is_cancelled(f.file_id)
                            for f in groups[next_sha]
                        ):
                            continue  # all files were cancelled or excluded: no OCR to run ahead
                        ocr_futures[next_sha] = ocr_pool.submit(
                            copy_context().run, ocr, next_sha, need[next_sha], shared.get(next_sha)
                        )
                        break
                error = ocr_errors.get(sha)
                for f in members:
                    if f.file_id in results:
                        continue
                    if error is None and self._is_cancelled(f.file_id):  # deleted while OCR ran
                        results[f.file_id] = CANCELLED
                        continue
                    if error is not None:
                        results[f.file_id] = error
                        continue
                    try:
                        results[f.file_id] = self._ingest(
                            f,
                            sha,
                            verdicts.get(f.file_id),
                            parse_entry=parse_hits.get(sha),
                            label_future=label_futures.get(f.file_id),
                        )
                    except CacheEntryRejected as exc:
                        # No OCR: the rejected entry would be kept and the
                        # paid result wasted.  The row fails; an operator re-runs the entry with force.
                        logger.warning(
                            "ocr_incremental: parse-cache entry of %s rejected (%s); %s fails without OCR",
                            _sha16(sha),
                            exc,
                            f.file_id,
                        )
                        results[f.file_id] = f"parse cache entry rejected: {exc}"
        finally:
            for ready, holder in doc_ready.values():
                holder[0] = None
                ready.set()
            if pool is not None:
                # A stopping batch lets the running label finish in its worker (a thread cannot be
                # interrupted) but cancels anything still queued and does not hold the batch open.
                pool.shutdown(wait=not self._stopping(), cancel_futures=True)
            if ocr_pool is not None:
                ocr_pool.shutdown(wait=not self._stopping(), cancel_futures=True)
        self._resolve_deferred(files, deferred, results)
        return results

    # ------------------------------------------------------------------ pass 0b / adoption

    def _pass_duplicates(self, live: Sequence[Any], results: dict[str, str | None]) -> None:
        """Pass 0b(a): a file whose sha256 is already a document of its target KB
        (``kb_content_hashes``: stock-built KBs too) is ingested as a duplicate: its refs are
        merged into that document's doc_meta entry and nothing else is done.  A replacement
        upload is left to the normal path (its old document must be removed)."""
        from .kb_hashes import kb_content_hashes

        # (kb_base, kb_id, raw name) that a replacement in this batch removes or rewrites
        replaced: dict[tuple[str, str, str], set[str]] = {}
        for g in live:
            if not getattr(g, "replaces", None):
                continue
            try:
                g_kb, g_base = self._target(g)
                names = {safe_raw_name(g.name)}
                if getattr(g, "replaces_name", None):
                    names.add(safe_raw_name(g.replaces_name))
            except Exception:
                continue
            for name in names:
                replaced.setdefault((str(g_base), str(g_kb), name), set()).add(g.file_id)
        by_kb: dict[tuple[str, str], dict[str, str]] = {}
        for f in live:
            if f.file_id in results or getattr(f, "replaces", None):
                continue
            try:
                kb_id, kb_base = self._target(f)
                key = (str(kb_base), str(kb_id))
                if key not in by_kb:
                    by_kb[key] = kb_content_hashes(Path(kb_base) / kb_id)
                same = sorted(name for name, sha in by_kb[key].items() if sha == str(f.sha256))
            except Exception:
                logger.exception(
                    "ocr_incremental: duplicate check of %s failed; the file goes on", f.file_id
                )
                continue
            if not same:
                continue
            original = same[0]
            if any(replaced.get((*key, name), set()) - {f.file_id} for name in same):
                logger.info(
                    "ocr_incremental: %s duplicates %s/%s, which a replacement in this batch changes; "
                    "normal path",
                    f.file_id,
                    kb_id,
                    original,
                )
                continue
            try:
                self._merge_duplicate_refs(Path(kb_base) / kb_id, Path(kb_base), original, f)
            except Exception as exc:
                logger.warning(
                    "ocr_incremental: ref merge for duplicate %s failed: %s", f.file_id, exc
                )
                results[f.file_id] = f"duplicate ref merge failed: {type(exc).__name__}: {exc}"
                continue
            results[f.file_id] = None
            self._details[f.file_id] = {
                "has_gaps": False,
                "gap_pages": [],
                "duplicate_of": original,
            }
            logger.info(
                "ocr_incremental: duplicate %s of %s/%s: refs merged, no OCR",
                f.file_id,
                kb_id,
                original,
            )

    @staticmethod
    def _merge_duplicate_refs(kb_dir: Path, kb_base: Path, raw_name: str, f: Any) -> None:
        """Append the file's refs to ``doc_meta.json[raw_name]["upload_refs"]`` (deduplicated by
        ``(file_id, filename)``); no other key and no other file is changed."""
        from .dedupe import DuplicateRefMerger

        DuplicateRefMerger.merge_into_doc_meta(
            Path(kb_dir),
            Path(kb_base),
            raw_name,
            [dict(r) for r in (getattr(f, "upload_refs", None) or []) if isinstance(r, dict)],
        )

    def _adopt_orphans(self, need: dict[str, Path]) -> None:
        """Before any OCR: complete paid books left in ``.work`` (a stopped batch) are adopted
        into the OCR cache (``adopt.adopt_books``, same gate as ``_store``); their shas need no OCR."""
        root = self.work_root / ".work"
        if not need or not root.is_dir():
            return
        from .adopt import adopt_books

        try:
            expected = {sha: page_count(source) for sha, source in need.items()}
            adopted = adopt_books(root, work_root=self.work_root, expected=expected)
        except Exception:
            logger.exception("ocr_incremental: adoption of left-over books failed")
            return
        for sha in adopted:
            need.pop(sha, None)
        if adopted:
            logger.info("ocr_incremental: adopted %d left-over paid book(s): no OCR", len(adopted))

    def _resolve_deferred(
        self,
        files: Sequence[Any],
        deferred: dict[str, tuple[Any, str, str]],
        results: dict[str, str | None],
    ) -> None:
        """A deferred upload (its original is in this batch): excluded when the original reached
        ``ingested``, otherwise back to ``queued`` without spending an attempt (next batch decides)."""

        def raw_name(g: Any) -> str | None:
            try:
                return safe_raw_name(g.name)
            except Exception:
                return None

        for file_id, (f, original_name, reason) in deferred.items():
            kb = self._target(f)
            original_ingested = any(
                g.file_id != file_id
                and raw_name(g) == original_name
                and self._target(g) == kb
                and g.file_id in results
                and results[g.file_id] is None
                for g in files
            )
            if original_ingested:
                results[file_id] = EXCLUDED_PREFIX + reason
                self._note_excluded_replacement(f, reason)
            else:
                results[file_id] = (
                    DEFERRED_PREFIX + reason
                )  # its original in this batch was not ingested

    def _not_in_library(self, f: Any) -> str | None:
        """Why a file queued from its library must not be paid for: it was deleted or replaced."""
        if not getattr(f, "in_library", False) or not Path(f.staged_path).is_file():
            return None
        kb_id, kb_base = self._target(f)
        try:
            found = library_name(
                kb_base / kb_id / "raw", safe_raw_name(f.name), str(f.sha256), Path(f.staged_path)
            )
        except OSError as exc:
            return f"{DEFERRED_PREFIX}the library could not be read: {type(exc).__name__}"
        return None if found else CANCELLED

    def _is_cancelled(self, file_id: str) -> bool:
        if self._cancelled is None:
            return False
        try:
            return bool(self._cancelled(file_id))
        except Exception:
            logger.exception("cancellation check failed for %s", file_id)
            return False

    def run_retries(self, kb_name: str | None = None) -> dict[str, str | None]:
        """Re-OCR only the ``retry_queued`` gap pages; write them back and re-index that document."""
        if self.review is None:
            return {}
        results: dict[str, str | None] = {}
        for row in self.review.pending_retries(kb_name):
            if self._stopping():
                break  # the rest stay retry_queued
            try:
                results[row["file_id"]] = self._retry(row)
            except ChainStopped:
                break  # shutdown: the pages stay retry_queued
            except Exception as exc:  # Back to needs_review with the error; no loop
                logger.exception("retry of %s failed", row.get("file_id"))
                error = f"retry failed: {type(exc).__name__}: {exc}"
                self._fail(row, error)
                results[row["file_id"]] = error
        return results

    def _fail(self, row: dict, error: str) -> None:
        try:
            self.review.fail_retry(row["kb_name"], row["file_id"], error)
        except Exception:
            logger.exception("could not return the pages of %s to needs_review", row["file_id"])

    def _resolve_all(self, row: dict, ok_pages: set[int], error: str | None = None) -> None:
        for page in row["pages"]:
            try:
                self.review.resolve(
                    row["kb_name"],
                    row["file_id"],
                    page,
                    ok=page in ok_pages,
                    error=None if page in ok_pages else (error or "no engine could read this page"),
                )
            except Exception:
                logger.exception("could not resolve review page %s of %s", page, row["file_id"])

    def _publish_retry(
        self, sha: str, doc: dict, chain: ChainResult, ok: set[int]
    ) -> tuple[dict, str | None]:
        """Stage a copy of the book dir with the new payloads and document, gate it, then
        swap it in.  A failing gate leaves the published cache untouched."""
        book = self.book_dir(sha)
        index = {int(p["page_index"]): i for i, p in enumerate(doc["pages"])}
        new_doc = copy.deepcopy(doc)
        for page in ok:
            new_doc["pages"][index[page]] = copy.deepcopy(chain.pages[page].record)
        stage = self.work_root / f".{_sha16(sha)}.retry-{uuid.uuid4().hex[:8]}"
        old = self.work_root / f".{_sha16(sha)}.old-{uuid.uuid4().hex[:8]}"
        try:
            shutil.copytree(book, stage)
            write_vendor_payloads(stage, archive_files(chain.archive))
            issues = validate_server_side(
                new_doc, page_count=len(new_doc["pages"]), entry_dir=stage
            )
            if issues:
                return doc, "server-side gate failed: " + "; ".join(issues[:5])
            atomic_write_json(stage / "ocr_pages.json", new_doc)
            meta = self._meta(sha)
            if meta:
                meta["gap_pages"] = self._gaps(new_doc)
                meta["page_engines"] = sorted(
                    {
                        str(p.get("engine") or "")
                        for p in new_doc.get("pages", [])
                        if isinstance(p, dict) and p.get("engine")
                    }
                )
                atomic_write_json(stage / "meta.json", meta)
            os.replace(book, old)
            try:
                os.replace(stage, book)
            except BaseException:
                os.replace(old, book)  # roll back: the published cache stays as it was
                raise
            stage = None
            shutil.rmtree(old, ignore_errors=True)
            return new_doc, None
        finally:
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)

    def _restore_book(self, sha256: str) -> None:
        """Caller holds the sha lock: a missing book dir with an ``.old-*`` copy is put back."""
        book = self.book_dir(sha256)
        if book.exists() or not self.work_root.is_dir():
            return
        for path in sorted(self.work_root.glob(f".{_sha16(sha256)}.old-*")):
            if path.is_dir() and _SWAP_RE.fullmatch(path.name):
                os.replace(path, book)
                logger.warning(
                    "restored OCR cache %s from an interrupted retry swap", _sha16(sha256)
                )
                return

    def sweep_swaps(self) -> list[str]:
        """Repair leftovers of an interrupted retry swap (start-up and hourly cleanup).

        ``.<sha16>.old-*`` whose book dir is missing is restored (never deleted: that would mean a
        re-OCR and a re-payment); an ``.old-*`` next to a present book dir and every ``.retry-*``
        stage are removed."""
        actions: list[str] = []
        if not self.work_root.is_dir():
            return actions
        for path in sorted(self.work_root.iterdir()):
            match = _SWAP_RE.fullmatch(path.name)
            if match is None or not path.is_dir():
                continue
            sha16, kind = match.group(1), match.group(2)
            with self._sha_lock(sha16):  # the lock is keyed by sha16
                if not path.exists():
                    continue
                book = self.work_root / sha16
                if kind == "old" and not book.exists():
                    os.replace(path, book)
                    actions.append(f"restored {sha16}")
                    logger.warning("restored OCR cache %s from an interrupted retry swap", sha16)
                else:
                    shutil.rmtree(path, ignore_errors=True)
                    actions.append(f"removed {path.name}")
        return actions

    def _retry(self, row: dict) -> str | None:
        sha = str(row["sha256"])
        source = Path(str(row.get("source_pdf") or ""))
        pages = [int(p) for p in row["pages"]]
        with self._sha_lock(sha):
            self._restore_book(sha)
            doc_path = self._book_document(sha)
            if doc_path is None:
                self._fail(row, "OCR result missing from the cache")
                return "OCR result missing from the cache"
            doc = json.loads(doc_path.read_text(encoding="utf-8"))
            by_page = {int(p["page_index"]): p for p in doc["pages"]}
            # Pages the shared cache already has (another KB's retry, or a crash after
            # the swap) are taken as they are; only the rest go to an engine.
            already = {p for p in pages if p in by_page and not self._is_gap(by_page[p])}
            todo = [p for p in pages if p in by_page and p not in already]
            fixed: set[int] = set()
            if todo:
                if not source.is_file():
                    self._fail(row, "source PDF for the retry is missing")
                    return "source PDF for the retry is missing"
                work = self.work_root / ".work" / f"retry-{_sha16(sha)}-{uuid.uuid4().hex[:8]}"
                try:  # the work dir goes on every exit, including a raise or a stop
                    chain = self._run_engines(sha, source, todo, work)
                    fixed = {
                        p
                        for p in todo
                        if p in chain.pages
                        and chain.pages[p].engine != MANUAL
                        and chain.pages[p].status == "ok"
                    }
                    if fixed:
                        doc, error = self._publish_retry(sha, doc, chain, fixed)
                        if error is not None:
                            self._cloud_calls(sha).forget()
                            self._fail(row, error)
                            return error
                        self._ack_saved(getattr(chain, "spend_refs", ()))
                    self._cloud_calls(sha).forget()
                finally:
                    shutil.rmtree(work, ignore_errors=True)
        ok = already | fixed
        if ok:
            error = self._reindex(row, sha, doc)
            if error is not None:  # Resolved only after a successful re-index
                self._fail(row, error)
                return error
        self._resolve_all(row, ok)
        return None

    @staticmethod
    def _is_gap(record: dict) -> bool:
        return record.get("engine") == MANUAL and not record.get("elements")

    def _reindex(self, row: dict, sha: str, doc: dict) -> str | None:
        """Only the retried document is re-indexed in its KB (``StepSet`` with ``reindex=True``)."""
        entry = (
            self.review.entry(row["kb_name"], row["file_id"])
            if hasattr(self.review, "entry")
            else None
        )
        meta = (entry or {}).get("meta") or {}
        job = IngestJob(
            kb_id=meta.get("kb_id") or row["kb_name"],
            kb_base=Path(meta.get("kb_base") or self.kb_base),
            raw_name=meta.get("raw_name") or safe_raw_name(row.get("name") or ""),
            sha256=sha,
            source_pdf=Path(str(row["source_pdf"])),
            ocr_pages_path=self.book_dir(sha) / "ocr_pages.json",
            tags=[],
            discipline="",
            source_kind=self.source_kind,
            upload_refs=[],
            file_id=row["file_id"],
            gap_pages=tuple(self._gaps(doc)),
            owner=meta.get("owner"),
            owner_role=meta.get("owner_role"),
            owner_username=meta.get("owner_username"),
            reindex=True,
            kb_key=row["kb_name"],
            upstream=self._upstream_for(self._meta(sha)),
        )
        try:
            ingest_document(job, self.steps)
        except Exception as exc:
            logger.warning(
                "re-index after retry of %s failed: %s: %s", row["file_id"], type(exc).__name__, exc
            )
            return f"reindex failed: {type(exc).__name__}: {exc}"
        return None
