"""Production ingest steps for the incremental OCR runner.

Each step runs in the uploader's scope (user and workspace of the KB's ``base_dir``), the way
the upload route's background task does, so path-service lookups (parse cache, KB root)
resolve to the KB the record names.

- ``import_cache``: ``scripts.import_ocr_cache.import_ocr_cache`` into the KB's parse cache
  (v2: vendor archive copied, ``ConsistencyGate`` checked).  A different ready entry for the
  same PDF is kept: the KB indexes that entry, no gaps are registered from the OCR
  cache and the manifest is not touched (``job.foreign_cache``).  A page-retry re-index
  replaces only an entry this pipeline imported; a foreign entry is a conflict.
- ``assemble``: the server-side gate against the cache entry (validate only).
- ``add_documents``: the KB must be ``library_search`` with ``parse_policy``
  ``cache_only`` (a cache miss fails; never a live parse).  Any other policy is fine for a file
  that was in the library already: it was parsed live without finding text, and the parse cache
  is read first.  Raw files are hardlinked;
  a document already in the KB (same sha256) is not added again, only its refs are merged.
  A replacement indexes the new document first and removes the old one only after that
  succeeded (see :meth:`ProductionSteps._replace`); a re-index re-adds the document, which
  the search service replaces under its stored document id (the old entries stay until the add succeeds).
- ``write_doc_meta``: ``ingest.write_doc_meta`` (+ ``kb_plan.json`` when configured, for
  admin account-level KBs only).
- ``write_manifest``: ``manifest.add_upstream`` on the cache entry (not on a foreign entry).
- ``write_bib`` (optional): the offline bibliographic record in the KB's doc_meta
  (``bib.py``); never fails the ingest and never uses the network.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import concurrent.futures
from contextlib import ExitStack, contextmanager
import contextvars
import json
import logging
from pathlib import Path
import threading
from typing import Any, Callable, Iterator

from deeptutor.services.rag.factory import LIBRARY_SEARCH_PROVIDER

from .engines import ChainResult
from .ingest import IngestJob, JobCancelled, StepSet, place_raw_file, safe_raw_name, write_doc_meta
from .manifest import add_upstream
from .merge import atomic_write_json, validate_server_side
from .scripts_path import ensure_scripts_importable
from .split import page_count

logger = logging.getLogger(__name__)

PLACED_MARKER = ".ocr_incremental_placed.json"
REPLACE_DIR = ".ocr-replace"

_loop_lock = threading.Lock()
_main_loop: asyncio.AbstractEventLoop | None = None


class ForeignCacheConflict(RuntimeError):
    """The parse cache holds an entry this pipeline did not import; it is never overwritten."""


class CacheEntryRejected(RuntimeError):
    """``assemble``: the parse-cache entry is unreadable or fails the server-side gate.  For a
    pass 0b(b) hit the runner fails the row without OCR."""


def bind_event_loop(loop: asyncio.AbstractEventLoop | None) -> None:
    """The server's event loop: async indexing calls from the runner thread run on it."""
    global _main_loop
    with _loop_lock:
        _main_loop = loop


def run_async(coro: Any) -> Any:
    """Run ``coro`` to completion from the runner thread.

    On the server loop when one is bound (pipelines cache loop-bound clients), with this
    thread's context variables (current user, workspace); otherwise on a fresh loop."""
    loop = _main_loop
    if loop is not None and loop.is_running():
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not loop:
            ctx = contextvars.copy_context()
            result: concurrent.futures.Future = concurrent.futures.Future()

            def start() -> None:
                try:
                    task = loop.create_task(coro, context=ctx)
                except BaseException as exc:  # loop closing
                    result.set_exception(exc)
                    return

                def done(t: asyncio.Task) -> None:
                    if t.cancelled():
                        result.cancel()
                    elif t.exception() is not None:
                        result.set_exception(t.exception())
                    else:
                        result.set_result(t.result())

                task.add_done_callback(done)

            loop.call_soon_threadsafe(start)
            return result.result()
    return asyncio.run(coro)


@contextmanager
def job_context(job: IngestJob) -> Iterator[None]:
    """Run as the uploader, inside the workspace that owns ``job.kb_base``."""
    with ExitStack() as stack:
        from deeptutor.access.account import reset_current_user, resolve_user, set_current_user

        token = set_current_user(resolve_user(str(job.owner or "")))
        stack.callback(reset_current_user, token)
        try:
            from deeptutor.services.workspace.knowledge import workspace_id_for_kb_base_dir

            workspace_id = workspace_id_for_kb_base_dir(job.kb_base)
        except Exception:
            workspace_id = None
        if workspace_id is not None:
            from deeptutor.services.workspace.context import workspace_context
            from deeptutor.services.workspace.knowledge import library_request

            stack.enter_context(workspace_context(workspace_id))
            token2 = library_request.set(False)
            stack.callback(library_request.reset, token2)
        yield


def _kb_entry(job: IngestJob) -> dict:
    from deeptutor.services.rag.doc_weights import kb_config_entry

    return kb_config_entry(Path(job.kb_base), job.kb_id)


def _content_hash(path: Path) -> str:
    from deeptutor.knowledge.staging import content_hash

    return content_hash(path)


class LibraryUnreadable(OSError):
    """The files of a library cannot be looked at now."""


def library_name(raw_dir: Path, name: str, sha256: str, copy: Path) -> str | None:
    """The name of this content in the library, ``name`` if it is still there.

    ``copy`` is any file with this content. Raises :class:`LibraryUnreadable` if the library is
    there and its files are not: that is no deletion.
    """
    from deeptutor.services.rag.attachment_library import find_same_file

    if raw_dir.parent.is_dir() and not raw_dir.is_dir():
        raise LibraryUnreadable("the files of the library are not there")
    if (raw_dir / name).is_file() and _content_hash(raw_dir / name) == sha256:
        return name
    return find_same_file(raw_dir, copy, sha256)


def restore_recognized_text(pdf: Path, cache_root: Path) -> bool:
    """Give a recognized PDF its lost parse-cache entry back from the stored paid result."""
    from .service import default_state_dir

    sha = _content_hash(pdf)
    book = default_state_dir() / "work" / sha[:16]
    try:
        meta = json.loads((book / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if meta.get("sha256") != sha or ChainResult.is_all_fallback(meta):
        return False
    ensure_scripts_importable()
    from scripts import import_ocr_cache

    result = import_ocr_cache.import_ocr_cache(
        pdf, book / "ocr_pages.json", cache_root, engine="ovisocr", signature=None
    )
    return result.get("status") != "failed"


class KbOps:
    """KB writes through the same service-backed document lifecycle as uploads."""

    def __init__(self, job: IngestJob, provider: str) -> None:
        self.job = job
        self.provider = provider
        self.kb_dir = job.kb_dir

    def hashes(self) -> dict[str, str]:
        """``kb_hashes.kb_content_hashes`` (stock-built KBs included).

        The ``file_hashes`` records that function leaves out (a nested replacement temp, a record
        whose raw file is gone) are kept as well, so the replacement and reclaim checks of
        :class:`ProductionSteps` keep their meaning."""
        from .kb_hashes import kb_content_hashes

        try:
            data = json.loads((self.kb_dir / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        recorded = data.get("file_hashes") if isinstance(data, dict) else None
        out = {str(k): v for k, v in recorded.items()} if isinstance(recorded, dict) else {}
        out.update(kb_content_hashes(self.kb_dir))
        return out

    def index(self, path: Path, *, allow_duplicates: bool) -> None:
        """Add OCR text through uploads, retaining the registry id on replacement."""
        from deeptutor.knowledge.add_documents import DocumentAdder

        adder = DocumentAdder(
            kb_name=self.job.kb_id, base_dir=str(self.job.kb_base), rag_provider=self.provider
        )
        staged = adder.add_documents([str(path)], allow_duplicates=allow_duplicates)
        if not staged:
            raise RuntimeError(f"{path.name} was not staged for indexing")
        result = run_async(adder.process_new_documents(staged, recognized=True))
        if result.has_failures:
            raise RuntimeError(f"indexing failed: {result.failure_summary()}")
        adder.update_metadata(result.processed_count)

    def unindex(self, raw_rel: str) -> None:
        from deeptutor.knowledge.document_registry import document_id_for_path
        from deeptutor.services.rag.factory import get_pipeline

        document_id = document_id_for_path(self.kb_dir / "metadata.json", raw_rel)
        run_async(
            get_pipeline(self.provider, kb_base_dir=str(self.job.kb_base)).remove_document(
                self.job.kb_id, raw_rel
            )
        )
        # A removed book's persisted reader TOC goes with it.
        try:
            from deeptutor.services.rag.book_catalog_builds import BookCatalogForget

            BookCatalogForget.forget(
                self.job.kb_id,
                Path(self.job.kb_base),
                document_id,
            )
        except Exception:  # noqa: BLE001 - index removal already happened
            logger.debug("could not forget the reader catalog of %r", document_id, exc_info=True)

    def remove_assets(self, raw_rel: str) -> None:
        from deeptutor.services.rag.visual_assets import VisualAssetStore

        VisualAssetStore(self.kb_dir).remove_source(raw_rel)

    def remove_raw(self, raw_rel: str) -> None:
        """Delete the raw file and its hash record (index entries untouched)."""
        from deeptutor.knowledge.add_documents import (
            _read_metadata,
            _write_metadata,
            remove_raw_document,
        )

        target = self.kb_dir / "raw" / raw_rel
        if target.exists():
            remove_raw_document(self.kb_dir, target)
            return
        path = self.kb_dir / "metadata.json"
        from deeptutor.services.file_io import shared_path_lock

        with shared_path_lock(path):
            data = _read_metadata(path)
            hashes = data.get("file_hashes")
            if isinstance(hashes, dict) and raw_rel in hashes:
                del hashes[raw_rel]
                _write_metadata(path, data)


class ProductionSteps:
    def __init__(
        self,
        *,
        plan_path: Path | None = None,
        ops_factory: Callable[[IngestJob, str], KbOps] | None = None,
        cache_root: Path | None = None,
        signature: str | None = None,
        bib_step: Callable[[IngestJob], None] | None = None,
    ) -> None:
        self.plan_path = Path(plan_path) if plan_path else None
        #: the offline bib step (``bib.make_write_bib_step``); ``None`` = no bib
        self.bib_step = bib_step
        self.ops_factory = ops_factory or KbOps
        #: fixed parse-cache root / signature (tests); production resolves both per job
        self.cache_root = Path(cache_root) if cache_root else None
        self.signature = signature

    def step_set(self) -> StepSet:
        return StepSet(
            import_cache=self.import_cache,
            assemble=self.assemble,
            add_documents=self.add_documents,
            write_doc_meta=self.write_doc_meta,
            write_manifest=self.write_manifest,
            write_bib=self.write_bib if self.bib_step is not None else None,
        )

    # -------------------------------------------------------------- import_cache

    @staticmethod
    def _ours(entry: Path, job: IngestJob) -> bool:
        """An entry this pipeline imported from the same OCR cache document."""
        try:
            manifest = json.loads((Path(entry) / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        source = str(manifest.get("import_source") or "")
        return bool(source) and Path(source) == Path(job.ocr_pages_path).expanduser().resolve()

    @staticmethod
    def _is_all_fallback_entry(entry: Path) -> bool:
        try:
            doc = json.loads((Path(entry) / "ocr_pages.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return ChainResult.is_all_fallback(doc)

    def import_cache(self, job: IngestJob) -> None:
        ensure_scripts_importable()
        from deeptutor.services.path_service import get_path_service
        from scripts import import_ocr_cache

        with job_context(job):
            cache_root = self.cache_root or get_path_service().get_parse_cache_root()
            kwargs = {"engine": "ovisocr", "signature": self.signature}
            result = import_ocr_cache.import_ocr_cache(
                job.source_pdf, job.ocr_pages_path, cache_root, **kwargs
            )
            if result.get("status") == "failed" and result.get("reason") == "existing_different":
                entry = Path(result["cache_dir"])
                if job.reindex:
                    if not self._ours(entry, job):
                        raise ForeignCacheConflict(
                            "parse cache holds a different entry for this PDF that this pipeline did not "
                            "import; it is not overwritten"
                        )
                    result = import_ocr_cache.import_ocr_cache(
                        job.source_pdf, job.ocr_pages_path, cache_root, force=True, **kwargs
                    )
                elif self._is_all_fallback_entry(entry):
                    result = import_ocr_cache.import_ocr_cache(
                        job.source_pdf, job.ocr_pages_path, cache_root, force=True, **kwargs
                    )
                else:
                    job.foreign_cache = True
                    job.notes.append(
                        "parse cache already holds a different entry for this PDF; it is kept"
                    )
                    logger.warning(
                        "parse cache entry %s kept: the KB indexes it; no gaps registered, manifest untouched",
                        entry,
                    )
                    job.entry_dir = entry
                    return
        if result.get("status") == "failed":
            raise RuntimeError(f"import_cache: {result.get('error')}")
        job.entry_dir = Path(result["cache_dir"])

    # -------------------------------------------------------------- assemble

    def assemble(self, job: IngestJob) -> None:
        entry = job.entry_dir
        if entry is None:
            raise RuntimeError("assemble: no parse-cache entry")
        if job.foreign_cache:
            return  # validate only what this pipeline produced; the kept entry is used as it is
        try:
            doc = json.loads((entry / "ocr_pages.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CacheEntryRejected(f"assemble: cache entry unreadable: {exc}") from exc
        issues = validate_server_side(doc, page_count=page_count(job.source_pdf), entry_dir=entry)
        if issues:
            raise CacheEntryRejected("assemble: server-side gate failed: " + "; ".join(issues[:5]))

    # -------------------------------------------------------------- add_documents

    def add_documents(self, job: IngestJob) -> None:
        with job_context(job):
            self._add_documents(job)
        self._schedule_catalog_prebuild(job)

    def _schedule_catalog_prebuild(self, job: IngestJob) -> None:
        """Pre-build the reader TOC of the document just indexed."""
        try:
            from types import SimpleNamespace

            from deeptutor.knowledge.document_registry import document_id_for_path
            from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild

            resource = SimpleNamespace(name=job.kb_id, base_dir=Path(job.kb_base))
            document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
            BookCatalogPrebuild.get().schedule(resource, document_id)
        except Exception:  # noqa: BLE001 - a pre-build never fails an ingest
            logger.debug("could not schedule the reader catalog prebuild", exc_info=True)

    def _add_documents(self, job: IngestJob) -> None:
        entry = _kb_entry(job)
        provider = str(entry.get("rag_provider") or "")
        if provider != LIBRARY_SEARCH_PROVIDER:
            raise RuntimeError(
                f"KB {job.kb_id} uses {provider or 'no'} provider; incremental OCR needs library_search"
            )
        live = job.in_library or job.reindex
        if entry.get("parse_policy") != "cache_only" and not live:
            raise RuntimeError(
                f"KB {job.kb_id} must have parse_policy cache_only (no live parse of OCR'd PDFs)"
            )
        if not job.kb_dir.is_dir():
            raise RuntimeError(f"KB directory {job.kb_id} does not exist")
        ops = self.ops_factory(job, provider)
        if job.reindex:
            # Keeping the registry entry lets the service replace text without an unindexed gap.
            ops.index(job.raw_path, allow_duplicates=True)
            return
        if job.replaces:
            self._replace(job, ops)
            return
        if job.in_library:
            job.raw_name = self._present_name(job)
        same = sorted(k for k, v in ops.hashes().items() if v == job.sha256)
        if same:
            job.raw_name = same[0]  # One document per content; only the refs are added
            job.notes.append("duplicate")
            self._index_other_copies(job, ops)
            return
        placed = self._place(job, job.raw_path, job.raw_name, ops)
        try:
            ops.index(job.raw_path, allow_duplicates=False)
        except Exception:
            if placed:  # add/delete only: a failed add removes the new raw file again
                job.raw_path.unlink(missing_ok=True)
                self._unmark(job, job.raw_name)
            raise
        self._unmark(job, job.raw_name)  # indexed: a real document now, never reclaimable
        self._index_other_copies(job, ops)

    @staticmethod
    def _index_other_copies(job: IngestJob, ops: Any) -> None:
        """The queue has one row for one content, but the student may have stored it twice."""
        if not job.in_library:
            return
        from deeptutor.knowledge.staging import content_hash
        from deeptutor.knowledge.textless import textless_files

        for name in sorted(textless_files(job.kb_dir) - {job.raw_name}):
            path = job.kb_dir / "raw" / name
            try:
                if content_hash(path) == job.sha256:
                    ops.index(path, allow_duplicates=True)
            except Exception:  # The book itself was read; it must not count as failed.
                logger.exception("could not index the copy %s of %s", name, job.raw_name)

    @staticmethod
    def _present_name(job: IngestJob) -> str:
        """Where the file is now; the student may have renamed, moved or deleted it."""
        found = library_name(job.kb_dir / "raw", job.raw_name, job.sha256, job.source_pdf)
        if found is None:
            raise JobCancelled(f"{job.raw_name} was deleted from the library")
        return found

    # -- raw placement --------------------------------------------------------

    def _marker(self, job: IngestJob) -> dict[str, str]:
        try:
            data = json.loads((job.kb_dir / PLACED_MARKER).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _mark(self, job: IngestJob, raw_rel: str, sha: str) -> None:
        data = self._marker(job)
        data[raw_rel] = sha
        atomic_write_json(job.kb_dir / PLACED_MARKER, data, indent=1)

    def _unmark(self, job: IngestJob, *raw_rels: str) -> None:
        """Prune marker entries once their file is indexed or removed."""
        if not job.kb_dir.is_dir():
            return  # never recreate a deleted KB directory
        data = self._marker(job)
        if not any(r in data for r in raw_rels):
            return
        for raw_rel in raw_rels:
            data.pop(raw_rel, None)
        try:
            if data:
                atomic_write_json(job.kb_dir / PLACED_MARKER, data, indent=1)
            else:
                (job.kb_dir / PLACED_MARKER).unlink(missing_ok=True)
        except OSError:
            logger.warning("could not prune the placement marker of %s", job.kb_id)

    def _place(self, job: IngestJob, target: Path, raw_rel: str, ops: KbOps) -> bool:
        """Place ``job.source_pdf`` at ``target``; ``True`` when this call created the file.

        An existing file with the job's content is used as it is (an interrupted run).  An
        existing file with other content is reclaimed only when this pipeline placed it (the
        marker names its hash) and it was never indexed; anything else is ``FileExistsError``."""
        if target.exists():
            current = _content_hash(target)
            if current == job.sha256:
                return False
            if self._marker(job).get(raw_rel) == current and raw_rel not in ops.hashes():
                target.unlink()
            else:
                raise FileExistsError(f"{raw_rel} already exists in {job.kb_id} with other content")
        job.ensure_live()  # the KB may have been deleted since the batch started (TOCTOU)
        self._mark(job, raw_rel, job.sha256)
        place_raw_file(job.source_pdf, target)
        return True

    def _remove_doc(self, ops: KbOps, raw_rel: str) -> None:
        ops.unindex(raw_rel)
        ops.remove_assets(raw_rel)
        ops.remove_raw(raw_rel)

    # -- replacement ("replace file") ---------------------------------------------

    def _replace(self, job: IngestJob, ops: KbOps) -> None:
        """New document first, old one after: a failure leaves the old document intact.

        Different name: place + index the new document, then remove the old one (index entries,
        visual assets, raw file, hash).  Same name: place the new file under
        ``raw/.ocr-replace/<id>/``, index it (proves it indexes), remove the old raw file (its
        index entries stay), link the new file to the name, re-index it there (replaces the old
        entries under that key), then remove the temporary document.  Every stage is idempotent:
        a re-run continues where the last one stopped and never removes a file holding the new
        content.  The replaced document's doc_meta refs move to the new one (write_doc_meta)."""
        old = safe_raw_name(job.replaces)
        new = job.raw_name
        raw = job.kb_dir / "raw"
        old_path = raw / old
        old_content = _content_hash(old_path) if old_path.is_file() else None
        if (
            old_content not in (None, job.sha256)
            and job.replaces_sha256
            and old_content != job.replaces_sha256
        ):
            raise RuntimeError(
                f"{old} now holds other content than the replaced document; nothing was removed"
            )
        if new != old:
            placed = self._place(job, job.raw_path, new, ops)
            try:
                ops.index(job.raw_path, allow_duplicates=True)
            except Exception:
                if placed:
                    job.raw_path.unlink(missing_ok=True)
                    self._unmark(job, new)
                raise
            self._unmark(job, new)
            if old_content != job.sha256:
                self._remove_doc(ops, old)
                self._unmark(job, old)
            return
        tag = str(job.file_id or job.sha256[:16])
        tmp_rel = f"{REPLACE_DIR}/{tag}/{Path(new).name}"
        tmp_path = raw / tmp_rel
        if old_content != job.sha256:
            placed = self._place(job, tmp_path, tmp_rel, ops)
            try:
                ops.index(tmp_path, allow_duplicates=True)
            except Exception:
                if placed:
                    tmp_path.unlink(missing_ok=True)
                    try:  # cleanup must not mask the original error
                        self._remove_doc(ops, tmp_rel)
                    except Exception:
                        logger.exception("cleanup of the temporary replacement %s failed", tmp_rel)
                    self._unmark(job, tmp_rel)
                raise
            # destructive from here; the old index entries stay until the final add
            job.ensure_live()
            ops.remove_assets(old)
            ops.remove_raw(old)
            place_raw_file(tmp_path, old_path)
        ops.index(old_path, allow_duplicates=True)
        if tmp_path.exists() or tmp_rel in ops.hashes():
            self._remove_doc(ops, tmp_rel)
        self._unmark(job, tmp_rel, old)
        try:
            tmp_path.parent.rmdir()
            tmp_path.parent.parent.rmdir()
        except OSError:
            pass

    # -------------------------------------------------------------- doc_meta / plan

    def write_doc_meta(self, job: IngestJob) -> None:
        if not job.reindex:
            from .bib import derive_classification

            # the runner's generic "upload" kind: use the doc_meta / kb_plan entry or the KB default
            derive_classification(job, self.plan_path)
        write_doc_meta(job)
        admin_kb = bool(job.kb_key) and not str(job.kb_key).startswith("u/")
        if self.plan_path is not None and self.plan_path.is_file() and admin_kb:
            self._update_plan(job)

    def _update_plan(self, job: IngestJob) -> None:
        """Admin account-level KBs only.  Idempotent: a replaced entry is removed
        (same name included) unless it already holds the new content; the new one is added once."""
        from deeptutor.services.rag.book_meta_publish import doc_meta_lock

        from .plan_update import append_documents, write_plan

        with doc_meta_lock(job.kb_base):
            plan = json.loads(self.plan_path.read_text(encoding="utf-8"))
            kb = (plan.get("kbs") or {}).get(job.kb_id)
            if kb is None:
                return
            original = list(kb.get("documents") or [])
            docs = [dict(d) for d in original]
            if job.replaces:
                old = safe_raw_name(job.replaces)
                docs = [
                    d
                    for d in docs
                    if d.get("sha256") == job.sha256
                    or not (
                        d.get("raw_name") == old
                        or (job.replaces_sha256 and d.get("sha256") == job.replaces_sha256)
                    )
                ]
            for doc in docs:
                if doc.get("sha256") != job.sha256:
                    continue
                # Keep the plan in step with doc_meta when a retry fills a label.
                if job.discipline and not doc.get("discipline"):
                    doc["discipline"] = job.discipline
                if job.fine_discipline and not doc.get("fine_discipline"):
                    doc["fine_discipline"] = job.fine_discipline
            changed = docs != original
            plan = json.loads(json.dumps(plan))
            plan["kbs"][job.kb_id]["documents"] = docs
            if not any(d.get("sha256") == job.sha256 for d in docs):
                doc = {
                    "raw_name": job.raw_name,
                    "sha256": job.sha256,
                    "kind": "pdf",
                    "source_path": job.raw_name,
                    "tags": list(job.tags),
                    "discipline": job.discipline,
                    "fine_discipline": job.fine_discipline,
                    "source_kind": job.source_kind,
                    "upload_refs": list(job.upload_refs),
                }
                plan = append_documents(plan, job.kb_id, [doc])
                changed = True
            if changed:
                write_plan(self.plan_path, plan)

    # -------------------------------------------------------------- manifest

    def write_manifest(self, job: IngestJob) -> None:
        if job.entry_dir is None or not job.upstream or job.foreign_cache:
            return
        add_upstream(job.entry_dir, job.upstream)

    # -------------------------------------------------------------- bib

    def write_bib(self, job: IngestJob) -> None:
        """Offline bibliographic record (no network); a page-retry re-index leaves the bib alone."""
        if self.bib_step is not None and not job.reindex:
            self.bib_step(job)


__all__ = [
    "CacheEntryRejected",
    "ForeignCacheConflict",
    "KbOps",
    "ProductionSteps",
    "bind_event_loop",
    "job_context",
    "run_async",
]
