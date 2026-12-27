"""Builds, updates and reads the page-located SQLite FTS5 full-text index of a library.

Per-KB ``parse_policy`` (``cache_only`` refuses live parsing) and
tag-weighted document scores.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import threading
from types import SimpleNamespace
from typing import Any, Callable, Iterable, Iterator

from deeptutor.knowledge.textless import forget_hashes, record_textless_files, was_indexed
from deeptutor.knowledge.unfinished import mark_unread
from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.services.file_io import atomic_write_json
from deeptutor.services.parsing import cache
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.parsing.progress import (
    IndexingCancelled,
    _redact,
    current_run,
    failure_code,
)
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag.doc_weights import doc_multipliers, kb_config_entry
from deeptutor.services.rag.index_versioning import (
    list_kb_versions,
    resolve_storage_dir_for_rebuild,
)
from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.linked_kb import files_inside
from deeptutor.services.rag.source_pages import (
    SourcePageError,
    build_pdf_documents,
    page_catalog,
    persist_page_catalog,
    source_digest,
)
from deeptutor.services.rag.tm_blocks import (
    AdapterSource,
    AlignmentChunkKey,
    LegacyDocumentAdapter,
    MarkdownBlockAdapter,
    OcrAdapterRegistry,
    PageAlignmentResolver,
    PageTextBuilder,
    SearchViewBuilder,
    TmBlocksCache,
    TmBlocksChunker,
    TmVisualAssetPublisher,
    TmVisualBlock,
)
from deeptutor.services.rag.tm_blocks.models import DerivationRule
from deeptutor.services.rag.tm_blocks.ocr_adapters import ocr_pages_digest
from deeptutor.utils.document_images import has_words
from deeptutor.utils.file_types import FileTypeRouter

from . import storage

# Derivation entry carrying the sha256 of the imported ocr_pages a cached
# tm_blocks document was converted from (stale-document check).
OCR_PAGES_STAMP = "ocr_pages_sha256"
from .section_view import SectionViewAnnotator
from .slides import SLIDE_SUFFIXES, slide_documents

PROVIDER = storage.PROVIDER
_DocumentLoader = Callable[[Path, Path], list[Any]]
_KB_WRITE_LOCKS: dict[str, threading.RLock] = {}
_KB_WRITE_LOCKS_GUARD = threading.Lock()


class FulltextIndexCacheMiss(FileNotFoundError):
    """The page-located FTS pipeline found no reusable MinerU parse."""


class FulltextIndexTextLost(RuntimeError):
    """A file whose text is in the index gave none this time; that text must stay."""


class FulltextIndexNeedsMineruParse(ValueError):
    """A PDF produced no searchable physical page text."""

    reason = "needs_mineru_parse"


def _kb_write_lock(kb_dir: Path) -> threading.RLock:
    key = str(Path(kb_dir).resolve())
    with _KB_WRITE_LOCKS_GUARD:
        return _KB_WRITE_LOCKS.setdefault(key, threading.RLock())


class FulltextIndex:
    """Manage a local FTS5 index with physical PDF page provenance."""

    def __init__(
        self,
        kb_base_dir: str | None = None,
        *,
        cache_root: str | Path | None = None,
        document_loader: _DocumentLoader | None = None,
        parse_service: Any | None = None,
        alignment_manifest: str | Path | None = None,
        alignment_source_dir: str | Path | None = None,
    ) -> None:
        self.logger = logging.getLogger(__name__)
        self.kb_base_dir = kb_base_dir or str(get_runtime_data_root() / "knowledge_bases")
        self.cache_root = Path(cache_root) if cache_root else None
        self._document_loader = document_loader
        self._parse_service = parse_service
        # document_key -> parse-cache signature used by the current load.
        self._parse_records: dict[str, dict[str, str]] = {}
        self._loaded_keys: set[str] = set()
        self._textless_keys: set[str] = set()
        #: What the current load could not read, by document key.
        self._unreadable: dict[str, tuple[Path, Exception]] = {}
        self._empty_pdf_error: FulltextIndexNeedsMineruParse | None = None
        self._alignment_manifest = alignment_manifest
        self._alignment_source_dir = (
            Path(alignment_source_dir)
            if alignment_source_dir
            else (
                Path(os.environ["TM_ALIGNMENT_SOURCE_DIR"])
                if os.environ.get("TM_ALIGNMENT_SOURCE_DIR")
                else None
            )
        )

    @contextmanager
    def _write_scope(self, kb_dir: Path) -> Iterator[None]:
        with _kb_write_lock(kb_dir):
            yield

    def _parser(self) -> Any:
        if self._parse_service is None:
            from deeptutor.services.parsing import get_parse_service

            self._parse_service = get_parse_service()
        return self._parse_service

    def _parse_cache_root(self) -> Path:
        return self.cache_root or get_path_service().get_parse_cache_root()

    def _load_mineru_pages(
        self,
        path: Path,
        kb_dir: Path,
        engine: str = "mineru",
    ) -> list[Any]:
        """Load page documents directly from a ready parse-cache entry.

        ``engine`` selects the parser signature and block adapter: ``mineru``
        (default), ``ovisocr`` or ``paddlevl``. Structured-OCR entries keep the
        ``ocr_pages`` document as ``ocr_pages.json`` at the entry root (or, if
        absent there, its content dir). Their crops go to
        ``<entry>/tm_crops/<adapter>@<version>/``, created on demand.
        """
        adapter = OcrAdapterRegistry.for_engine(engine)
        engine = adapter.name
        raw = (kb_dir / "raw").resolve()
        if not path.resolve().is_relative_to(raw):
            return []
        try:
            parser = get_parser(engine)
            signature = parser.signature(parser.resolve_config()).hash()
        except Exception as exc:
            raise FulltextIndexCacheMiss(
                f"The current {engine} parser is unavailable for {path.name}: {exc}"
            ) from exc
        source_hash = cache.source_hash_from_path(path)
        hit = cache.lookup_with_fallback(
            self._parse_cache_root(), source_hash, signature, engine
        )
        if hit is not None:
            signature = hit.name  # The signature actually used
        if hit is None:
            raise FulltextIndexCacheMiss(
                f"No {engine} parse cache for {path.name} at signature {signature}; "
                f"{self._IMPORT_HINTS.get(engine, self._IMPORT_HINTS['mineru'])}"
            )
        markdown, blocks, assets = cache.load_ir(hit)
        try:
            artifact_dir = cache.find_content_dir(hit)
        except (OSError, ValueError):
            artifact_dir = None
        crops_dir: Path | None = None
        parsed = SimpleNamespace(
            markdown=markdown,
            blocks=blocks,
            asset_dir=assets,
            artifact_dir=artifact_dir,
            engine=engine,
            parser_signature=signature,
        )
        if engine != "mineru":
            parsed.ocr_pages = self._read_ocr_pages(hit, artifact_dir, engine, path)
            ocr_digest = ocr_pages_digest(parsed.ocr_pages)
            self._check_manifest_digest(hit, ocr_digest, engine, path)
            crops_dir = Path(hit) / "tm_crops" / f"{adapter.name}@{adapter.version}"
            parsed.asset_dir = crops_dir
        source = AdapterSource(
            path=path,
            kb_dir=kb_dir,
            document_key=self._document_key(path, kb_dir),
            source_digest=source_digest(path),
            parsed=parsed,
        )
        blocks_cache = TmBlocksCache(self._parse_cache_root())
        document = blocks_cache.lookup(
            source.source_digest,
            signature,
            adapter.name,
            adapter.version,
        )
        if document is not None and crops_dir is not None and not self._crops_present(
            document, crops_dir
        ):
            document = None  # a crop file is gone: re-convert, which re-crops
        if document is not None and engine != "mineru":
            if document.derivations.get(OCR_PAGES_STAMP) is None or (
                document.derivations[OCR_PAGES_STAMP].version != ocr_digest
            ):
                document = None  # imported ocr_pages changed: re-convert
        if document is None:
            try:
                document = adapter.convert(source)
            except (ValueError, SourcePageError) as exc:
                message = (
                    f"The {engine} parse-cache entry for {path.name} cannot be "
                    f"converted: {exc}"
                )
                self.logger.warning(message)
                raise FulltextIndexCacheMiss(message) from exc
            if engine != "mineru":
                document.derivations[OCR_PAGES_STAMP] = DerivationRule(
                    name=OCR_PAGES_STAMP, version=ocr_digest
                )
            blocks_cache.store(document)
        self._parse_records[source.document_key] = {
            "source_digest": source.source_digest,
            "engine": engine,
            "parser_signature": signature,
        }
        return PageTextBuilder(
            path,
            document_key=source.document_key,
            asset_dir=crops_dir if crops_dir is not None else assets,
        ).build(document)

    def _check_manifest_digest(
        self, entry: Path, digest: str, engine: str, path: Path
    ) -> None:
        """A manifest ``ocr_pages_sha256`` that disagrees with the file is a miss."""
        try:
            manifest = json.loads((Path(entry) / cache.MANIFEST_FILENAME).read_text("utf-8"))
        except (OSError, ValueError):
            return
        recorded = manifest.get("ocr_pages_sha256") if isinstance(manifest, dict) else None
        if recorded and recorded != digest:
            message = (
                f"The {engine} parse-cache entry for {path.name} has an ocr_pages.json "
                "that does not match its manifest."
            )
            self.logger.warning(message)
            raise FulltextIndexCacheMiss(message)

    _IMPORT_HINTS = {
        "mineru": "import the read-only artifact with scripts/import_mineru_cache.py.",
        "ovisocr": "import the OvisOCR3 ocr_pages result with scripts/import_ocr_cache.py.",
        "paddlevl": "import the PaddleOCR-VL ocr_pages result with scripts/import_ocr_cache.py.",
    }

    @staticmethod
    def _crops_present(document: Any, crops_dir: Path) -> bool:
        return all(
            (crops_dir / block.image_path).is_file()
            for page in document.pages
            for block in page.blocks
            if block.image_path
        )

    def _read_ocr_pages(
        self,
        entry: Path,
        artifact_dir: Path | None,
        engine: str,
        path: Path,
    ) -> dict[str, Any]:
        """Load ``ocr_pages.json`` (entry root first, then content dir).

        The parse-cache entry exists here, so a missing, corrupt or invalid
        file is logged at WARNING (distinct from "no entry") before the miss.
        """
        candidates = [Path(entry) / "ocr_pages.json"]
        if artifact_dir is not None:
            candidates.append(Path(artifact_dir) / "ocr_pages.json")
        problem = "missing"
        for target in candidates:
            if not target.is_file():
                continue
            try:
                payload = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                problem = f"corrupt ({target}: {exc})"
                continue
            if (
                isinstance(payload, dict)
                and payload.get("schema") == "ocr_pages"
                # v1 and v2 documents; ``type is int`` keeps
                # ``True`` (== 1) and floats out.
                and type(payload.get("version")) is int
                and payload.get("version") in (1, 2)
                and payload.get("engine") == engine
                and isinstance(payload.get("pages"), list)
            ):
                return payload
            problem = f"invalid ({target})"
        message = (
            f"The {engine} parse-cache entry for {path.name} has an ocr_pages.json "
            f"that is {problem}."
        )
        self.logger.warning(message)
        raise FulltextIndexCacheMiss(message)

    @staticmethod
    def _document_key(path: Path, kb_dir: Path) -> str:
        resolved = path.resolve()
        raw = (kb_dir / "raw").resolve()
        try:
            return resolved.relative_to(raw).as_posix()
        except ValueError:
            return path.name

    @staticmethod
    def _source_digest(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        return digest.hexdigest()

    @staticmethod
    def _block_text(blocks: list[dict[str, Any]] | None) -> str:
        parts = [
            str(block.get("text") or block.get("content") or "").strip()
            for block in (blocks or [])
            if isinstance(block, dict)
        ]
        return "\n\n".join(part for part in parts if part)

    def _section_documents(
        self,
        path: Path,
        kb_dir: Path,
        text: str,
        *,
        align_pages: bool = False,
    ) -> list[Any]:
        key = self._document_key(path, kb_dir)
        parsed = SimpleNamespace(
            markdown=text,
            parser_signature="",
            engine="markdown",
        )
        source = AdapterSource(
            path=path,
            kb_dir=kb_dir,
            document_key=key,
            source_digest=source_digest(path),
            parsed=parsed,
        )
        document = MarkdownBlockAdapter().convert(source)
        pages = PageTextBuilder(
            path,
            document_key=key,
            asset_dir=getattr(parsed, "asset_dir", None),
        ).build(document)
        if not align_pages:
            return pages
        return PageAlignmentResolver(
            cache_root=self._parse_cache_root(),
            manifest=self._alignment_manifest,
            source_dir=self._alignment_source_dir,
        ).resolve(path, kb_dir, pages)

    VALID_PARSE_POLICIES = ("live", "cache_only")

    def _policy_args(self, kb_name: str) -> dict[str, str]:
        """Keyword for the loaders; empty for ``live`` so the default call is unchanged."""
        policy = self._parse_policy(kb_name)
        return {} if policy == "live" else {"parse_policy": policy}

    def _parse_policy(self, kb_name: str) -> str:
        """``kb_config.json`` ``parse_policy`` of ``kb_name``: ``live`` (default) or ``cache_only``.

        A missing key means ``live``; any other value is an error, never a silent ``live``.
        """
        entry = kb_config_entry(Path(self.kb_base_dir), kb_name)
        policy = entry.get("parse_policy")
        if policy is None:
            return "live"
        if policy not in self.VALID_PARSE_POLICIES:
            raise ValueError(
                f"Knowledge base '{kb_name}' has unknown parse_policy {policy!r}; "
                f"expected one of {', '.join(self.VALID_PARSE_POLICIES)}."
            )
        return str(policy)

    def _load_pdf_pages(
        self, path: Path, kb_dir: Path, parse_policy: str = "live"
    ) -> list[Any]:
        """Use a ready parse cache (ovisocr, paddlevl, mineru), then the active parser."""
        configured: str | None = None
        try:
            configured = str(self._parser().active_engine() or "")
        except Exception:
            configured = None
        if configured not in ("ovisocr", "paddlevl"):
            configured = None
        reasons: list[str] = []
        for engine in OcrAdapterRegistry.engine_order(configured):
            try:
                return self._load_mineru_pages(path, kb_dir, engine)
            except FulltextIndexCacheMiss as exc:
                reasons.append(str(exc))
                self.logger.info("%s; trying the next engine", exc)
        if parse_policy == "cache_only":
            raise FulltextIndexCacheMiss(
                f"{path.name} (sha256 {cache.source_hash_from_path(path)}): "
                f"{' | '.join(reasons)}"
            )
        self.logger.info("no parse cache for %s; falling back to the active parser", path.name)

        from deeptutor.services.parsing import ParserError

        try:
            parsed = self._parser().parse(path)
        except ParserError as exc:
            if "no content" in str(exc).casefold():
                raise FulltextIndexNeedsMineruParse(
                    f"No searchable text was extracted from {path.name}; "
                    "parse it with MinerU before indexing."
                ) from exc
            raise
        return build_pdf_documents(path, parsed, kb_dir)

    def _load_source_documents(
        self, path: Path, kb_dir: Path, parse_policy: str = "live"
    ) -> list[Any]:
        if self._document_loader is not None:
            loaded = self._document_loader(path, kb_dir)
            first_metadata = (
                dict(getattr(loaded[0], "metadata", {}) or {}) if loaded else {}
            )
            source = AdapterSource(
                path=path,
                kb_dir=kb_dir,
                document_key=str(
                    first_metadata.get("document_key")
                    or self._document_key(path, kb_dir)
                ),
                source_digest="",
                parsed=SimpleNamespace(documents=loaded),
            )
            return self._built_pages(source)
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            return self._load_pdf_pages(path, kb_dir, parse_policy)
        if suffix in {".md", ".markdown", ".txt", ".text"}:
            text = FileTypeRouter.decode_bytes(path.read_bytes())
            return self._section_documents(
                path,
                kb_dir,
                text,
                align_pages=suffix in {".md", ".markdown"},
            )
        if suffix in SLIDE_SUFFIXES:
            # Read as text and never recognized, so ``cache_only`` allows it, as it does Markdown.
            digest = self._source_digest(path)
            slides = slide_documents(
                path, source_digest=digest, cache_root=self._parse_cache_root()
            )
            if not slides:
                return []
            return self._built_pages(
                AdapterSource(
                    path=path,
                    kb_dir=kb_dir,
                    document_key=self._document_key(path, kb_dir),
                    source_digest=digest,
                    parsed=SimpleNamespace(documents=slides),
                )
            )
        if suffix == ".docx":
            if parse_policy == "cache_only":
                raise FulltextIndexCacheMiss(
                    f"{path.name} (sha256 {cache.source_hash_from_path(path)}): a .docx "
                    "is always parsed live, which parse_policy cache_only forbids; "
                    "convert it to PDF or markdown first."
                )
            parsed = self._parser().parse(path)
            text = str(parsed.markdown or "").strip() or self._block_text(parsed.blocks)
            return self._section_documents(path, kb_dir, text if has_words(text) else "")
        self.logger.warning("fulltext_index skips unsupported source: %s", path.name)
        return []

    @staticmethod
    def _built_pages(source: AdapterSource) -> list[Any]:
        document = LegacyDocumentAdapter().convert(source)
        return PageTextBuilder(
            source.path, document_key=source.document_key, asset_dir=None
        ).build(document)

    @staticmethod
    def _chunk_documents(
        documents: Iterable[Any],
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        catalog_documents: list[Any] = []
        chunks: list[dict[str, Any]] = []
        search_view_builder = SearchViewBuilder()
        for document in documents:
            metadata = dict(getattr(document, "metadata", {}) or {})
            page_index = metadata.get("page_index")
            if not metadata.get("document_key") or not metadata.get("source_digest"):
                continue
            is_page = type(page_index) is int and page_index >= 0
            if is_page:
                if type(metadata.get("page")) is not int:
                    continue
                catalog_documents.append(
                    SimpleNamespace(metadata={**metadata, "locator_kind": "page"})
                )
                if metadata.get("page_status") != "searchable":
                    continue
                page = metadata["page"]
                page_label = metadata.get("page_label")
                section = None
                locator_kind = "page"
            else:
                page = None
                page_label = None
                section = metadata.get("section")
                locator_kind = "section"
            for view in TmBlocksChunker().views(
                document,
                include_reference=True,
            ):
                content = view.content
                # MarkdownChunkInventory hashes the plain chunk text, so the
                # key must stay on ``search_text`` even though ``content`` now
                # carries a Markdown table.
                chunk_key = AlignmentChunkKey.of(metadata, view.search_text)
                chunk = {
                    "document_key": metadata["document_key"],
                    "source_digest": metadata["source_digest"],
                    "file_name": metadata.get("file_name")
                    or Path(metadata["document_key"]).name,
                    "page_index": page_index if is_page else None,
                    "page": page,
                    "page_label": page_label,
                    "section": section,
                    "locator_kind": locator_kind,
                    "content": content,
                    # ``content`` is the stored source view the writer reads;
                    # FTS indexes the unchanged plain ``search_text``.
                    "search_view": search_view_builder.build(view.search_text),
                    "block_ids": list(view.block_ids),
                    "reference_text": view.reference_text,
                    "page_source": None,
                    "alignment_score": None,
                    "alignment_method": None,
                }
                locator = getattr(document, "chunk_locators", {}).get(chunk_key)
                if locator is not None:
                    chunk.update(locator.chunk_fields())
                chunks.append(chunk)
        return catalog_documents, chunks

    def _load_chunks(
        self,
        file_paths: list[str],
        kb_dir: Path,
        parse_policy: str = "live",
        *,
        skip_unreadable: bool = False,
    ) -> tuple[
        list[Any],
        list[dict[str, Any]],
        list[str],
        list[TmVisualBlock],
    ]:
        catalog_documents: list[Any] = []
        chunks: list[dict[str, Any]] = []
        visual_blocks: list[TmVisualBlock] = []
        accepted: list[str] = []
        cache_misses: list[str] = []
        self._parse_records = {}
        self._loaded_keys = set()
        self._textless_keys = set()
        self._unreadable = {}
        self._empty_pdf_error = None
        for raw_path in file_paths:
            path = Path(raw_path)
            document_key = self._document_key(path, kb_dir)
            try:
                documents, page_documents, page_chunks = self._read_file(
                    path, kb_dir, document_key, parse_policy
                )
            except FulltextIndexCacheMiss as exc:
                if parse_policy != "cache_only":
                    self._leave_out(path, document_key, exc)
                    if not skip_unreadable:
                        raise
                    continue
                cache_misses.append(str(exc))  # every miss is reported at once
                continue
            except FulltextIndexNeedsMineruParse as exc:
                self._textless_keys.add(document_key)
                self._empty_pdf_error = exc
                self.logger.warning("%s", exc)
                if run := current_run():
                    run.document(
                        path,
                        "failed",
                        reason="needs_mineru_parse",
                        detail=str(exc),
                    )
                continue
            except IndexingCancelled:
                raise
            except Exception as exc:
                self._leave_out(path, document_key, exc)
                if not skip_unreadable:
                    raise
                continue
            if not page_chunks:
                self._textless_keys.add(document_key)
            if path.suffix.lower() == ".pdf" and not page_chunks:
                exc = FulltextIndexNeedsMineruParse(
                    f"No searchable text was extracted from {path.name}; "
                    "parse it with MinerU before indexing."
                )
                self._empty_pdf_error = exc
                self.logger.warning("%s", exc)
                if run := current_run():
                    run.document(
                        path,
                        "failed",
                        reason="needs_mineru_parse",
                        detail=str(exc),
                    )
                continue
            if page_chunks:
                accepted.append(str(path))
                self._loaded_keys.add(document_key)
            catalog_documents.extend(page_documents)
            chunks.extend(page_chunks)
            visual_blocks.extend(
                visual
                for document in documents
                for visual in getattr(document, "visual_blocks", ())
            )
        self._parse_records = {
            key: value
            for key, value in self._parse_records.items()
            if key in self._loaded_keys
        }
        if cache_misses:
            missed = FulltextIndexCacheMiss(
                f"parse_policy cache_only: {len(cache_misses)} document(s) have no usable "
                "parse cache; live parsing is disabled for this knowledge base.\n- "
                + "\n- ".join(cache_misses)
            )
            mark_unread(missed)
            raise missed
        return catalog_documents, chunks, accepted, visual_blocks

    def _leave_out(self, path: Path, document_key: str, error: Exception) -> None:
        """Record a file that could not be read."""
        mark_unread(error)
        self._unreadable[document_key] = (path, error)
        self.logger.warning("Could not read %s: %s", path.name, error)
        if run := current_run():
            run.document(path, "failed", reason=failure_code(error), detail=_redact(str(error)))

    @property
    def unreadable_keys(self) -> set[str]:
        """The files that the last rebuild could not read."""
        return set(self._unreadable)

    def _keep_old_text(
        self, kb_dir: Path, connection: sqlite3.Connection, storage_dir: Path
    ) -> list[str]:
        """Copy what the previous index has of unreadable files that did not change.

        Their text may come from paid recognition. Returns the paths of the files kept.
        """
        previous = self._fulltext_index_version(kb_dir)
        if previous is None or not self._unreadable:
            return []
        kept: list[str] = []
        signatures = storage.read_parse_signatures(previous)
        for key, (path, _error) in self._unreadable.items():
            try:
                digest = self._source_digest(path)
                if storage.copy_document(
                    storage.database_path(previous), connection, key, source_digest=digest
                ):
                    kept.append(key)
            except (OSError, storage.FtsStorageError, sqlite3.Error) as exc:
                self.logger.error("The indexed text of %s could not be kept: %s", path.name, exc)
        if kept:
            persist_page_catalog(
                [
                    SimpleNamespace(metadata=page)
                    for page in page_catalog(previous)
                    if page.get("document_key") in kept
                ],
                storage_dir,
            )
            self._parse_records.update(
                {key: signatures[key] for key in kept if key in signatures}
            )
        return [str(self._unreadable[key][0]) for key in kept]

    def _read_file(
        self, path: Path, kb_dir: Path, document_key: str, parse_policy: str
    ) -> tuple[list[Any], list[Any], list[dict[str, Any]]]:
        policy = {"parse_policy": parse_policy} if parse_policy != "live" else {}

        def read() -> tuple[list[Any], list[Any], list[dict[str, Any]]]:
            documents = self._load_source_documents(path, kb_dir, **policy)
            return documents, *self._chunk_documents(documents)

        try:
            found = read()
            if found[2]:
                return found
            error = None
        except (FulltextIndexNeedsMineruParse, FulltextIndexCacheMiss) as exc:
            error = exc
        if path.suffix.lower() == ".pdf" and was_indexed(kb_dir, document_key, path):
            # The same content had text: its recognized text was lost, and may have been paid for.
            from deeptutor.services.ocr_incremental.steps import restore_recognized_text

            if restore_recognized_text(path, self._parse_cache_root()) and (found := read())[2]:
                return found
            if not isinstance(error, FulltextIndexCacheMiss):
                raise FulltextIndexTextLost(f"The text of {path.name}, indexed before, could not be read.")
        if error is not None:
            raise error
        return found

    def _record_textless(self, kb_dir: Path) -> None:
        record_textless_files(
            kb_dir,
            read=self._loaded_keys | self._textless_keys,
            textless=self._textless_keys,
        )

    def _took_in_text(self) -> bool:
        if not self._loaded_keys and self._empty_pdf_error is not None:
            raise self._empty_pdf_error
        return bool(self._loaded_keys)

    @staticmethod
    def _fulltext_index_version(kb_dir: Path) -> Path | None:
        for entry in list_kb_versions(kb_dir):
            if (
                entry.get("provider") == PROVIDER
                and entry.get("signature") == PROVIDER
                and entry.get("ready")
            ):
                path = Path(str(entry["storage_path"]))
                meta = FulltextIndex._read_meta(path / "meta.json")
                if isinstance(meta, dict) and meta.get("state") not in (
                    None,
                    "published",
                ):
                    continue
                if storage.database_path(path).is_file():
                    return path
        return None

    @staticmethod
    def _read_meta(path: Path) -> dict[str, Any] | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    @staticmethod
    def _group_chunks(
        chunks: list[dict[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        by_document: dict[str, list[dict[str, Any]]] = {}
        for chunk in chunks:
            by_document.setdefault(chunk["document_key"], []).append(chunk)
        return by_document

    def _with_section_titles(
        self,
        chunks: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Add catalog section titles to page chunks' search views.

        Returns the chunks and the document keys whose catalog was not ready.
        """
        try:
            cache_root: Path | None = self._parse_cache_root()
        except Exception:  # noqa: BLE001 - no path service means no catalog
            cache_root = None
        annotator = SectionViewAnnotator(cache_root, self._parse_records)
        return annotator.annotate(chunks), list(annotator.catalog_missing)

    @staticmethod
    def _merged_catalog_missing(
        storage_dir: Path,
        document_keys: Iterable[str],
        missing: list[str],
    ) -> list[str]:
        """Previous ``catalog_missing`` minus re-indexed documents, plus new ones."""
        meta = FulltextIndex._read_meta(Path(storage_dir) / "meta.json") or {}
        previous = meta.get("catalog_missing")
        replaced = {str(key) for key in document_keys}
        kept = [
            str(key)
            for key in (previous if isinstance(previous, list) else [])
            if str(key) not in replaced
        ]
        return [*kept, *missing]

    @classmethod
    def _replace_index_documents(
        cls,
        connection: sqlite3.Connection,
        *,
        kb_dir: Path,
        chunks: list[dict[str, Any]],
        visual_blocks: list[TmVisualBlock],
    ) -> None:
        records = TmVisualAssetPublisher(kb_dir).publish(visual_blocks)
        visuals_by_document: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            visuals_by_document.setdefault(
                str(record["source_path"]),
                [],
            ).append(record)
        for document_key, document_chunks in cls._group_chunks(chunks).items():
            storage.replace_document(
                connection,
                document_key=document_key,
                chunks=document_chunks,
            )
            storage.VisualIndexStore.replace_document(
                connection,
                document_key=document_key,
                records=visuals_by_document.get(document_key, []),
            )

    def _initialize_sync(self, kb_name: str, file_paths: list[str], **kwargs: Any) -> bool:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        policy_args = self._policy_args(kb_name)
        with self._write_scope(kb_dir):
            storage_dir = resolve_storage_dir_for_rebuild(kb_dir, None, publication_guard=True)
            try:
                catalog_documents, chunks, accepted, visual_blocks = self._load_chunks(
                    file_paths,
                    kb_dir,
                    **policy_args,
                    **({"skip_unreadable": True} if kwargs.get("skip_unreadable") else {}),
                )
                forget_hashes(kb_dir, self._textless_keys)
                self._record_textless(kb_dir)
                if not chunks and not self._textless_keys and not self._unreadable:
                    raise ValueError("No searchable content was found for the full-text index.")
                chunks, catalog_missing = self._with_section_titles(chunks)
                connection = storage.LocatorSchema.create(
                    storage.database_path(storage_dir)
                )
                try:
                    with connection:
                        self._replace_index_documents(
                            connection,
                            kb_dir=kb_dir,
                            chunks=chunks,
                            visual_blocks=visual_blocks,
                        )
                        kept = self._keep_old_text(kb_dir, connection, storage_dir)
                        storage.optimize(connection)
                finally:
                    connection.close()
                if self._unreadable and not (chunks or self._textless_keys or kept):
                    raise next(iter(self._unreadable.values()))[1]
                accepted.extend(kept)
                persist_page_catalog(catalog_documents, storage_dir)
                storage.write_parse_signatures(storage_dir, self._parse_records)
                storage.LocatorSchema.write_metadata(
                    storage_dir, catalog_missing=catalog_missing
                )
                (storage_dir / ".building.json").unlink(missing_ok=True)
                callback = kwargs.get("indexed_file_callback")
                if callback:
                    callback(accepted)
                return True
            except Exception:
                shutil.rmtree(storage_dir, ignore_errors=True)
                raise

    def _build_whole_library(
        self, kb_name: str, kb_dir: Path, file_paths: list[str], **kwargs: Any
    ) -> bool:
        """Add files where no index exists.

        Without the files stored before, a library that lost its index would look complete
        while only the new files can be found.
        """
        added = {self._document_key(Path(path), kb_dir) for path in file_paths}
        raw_dir = kb_dir / "raw"
        stored = FileTypeRouter.collect_supported_files(raw_dir, recursive=True)
        others = [
            str(path)
            for path in files_inside(raw_dir, stored)
            if self._document_key(path, kb_dir) not in added
        ]
        if others:
            kwargs["skip_unreadable"] = True
        self._initialize_sync(kb_name, [*file_paths, *others], **kwargs)
        # Their content is not in the index, so sending them again must read them again.
        forget_hashes(kb_dir, self._unreadable)
        for key, (_path, error) in self._unreadable.items():
            if key in added:
                raise error
        self._loaded_keys &= added
        return self._took_in_text()

    async def initialize(self, kb_name: str, file_paths: list[str], **kwargs: Any) -> bool:
        """Build a new index. Files that cannot be read are left out, unless none can."""
        kwargs["skip_unreadable"] = True
        return await asyncio.to_thread(self._initialize_sync, kb_name, list(file_paths), **kwargs)

    def _add_sync(self, kb_name: str, file_paths: list[str], **kwargs: Any) -> bool:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        policy_args = self._policy_args(kb_name)
        with self._write_scope(kb_dir):
            storage_dir = self._fulltext_index_version(kb_dir)
            if storage_dir is None:
                return self._build_whole_library(kb_name, kb_dir, file_paths, **kwargs)
            database_path = storage.database_path(storage_dir)
            probe = storage.connect_database(database_path)
            try:
                try:
                    storage.assert_current_schema(probe)
                except storage.FtsSchemaMismatch as exc:
                    raise storage.NeedsReindexError(str(exc)) from exc
            finally:
                probe.close()
            catalog_documents, chunks, accepted, visual_blocks = self._load_chunks(
                file_paths,
                kb_dir,
                **policy_args,
            )
            # In this order a stop in between never hides that the old text is gone, and never
            # makes the old file count as indexed when it is sent again.
            forget_hashes(kb_dir, self._textless_keys)
            for document_key in self._textless_keys:
                self._remove_from_index(storage_dir, document_key)
            self._record_textless(kb_dir)
            if not self._took_in_text():
                return False
            chunks, catalog_missing = self._with_section_titles(chunks)
            catalog_missing = self._merged_catalog_missing(
                storage_dir,
                (str(chunk["document_key"]) for chunk in chunks),
                catalog_missing,
            )
            connection = storage.connect_database(database_path)
            try:
                try:
                    storage.LocatorSchema.assert_schema(connection)
                except storage.FtsSchemaMismatch as exc:
                    raise storage.NeedsReindexError(str(exc)) from exc
                with connection:
                    self._replace_index_documents(
                        connection,
                        kb_dir=kb_dir,
                        chunks=chunks,
                        visual_blocks=visual_blocks,
                    )
                    storage.optimize(connection)
            finally:
                connection.close()
            persist_page_catalog(catalog_documents, storage_dir)
            storage.write_parse_signatures(
                storage_dir,
                self._parse_records,
                replaced=self._loaded_keys,
                merge=True,
            )
            storage.LocatorSchema.write_metadata(
                storage_dir, catalog_missing=catalog_missing
            )
            callback = kwargs.get("indexed_file_callback")
            if callback:
                callback(accepted)
            return True

    async def add_documents(self, kb_name: str, file_paths: list[str], **kwargs: Any) -> bool:
        return await asyncio.to_thread(self._add_sync, kb_name, list(file_paths), **kwargs)

    def _search_sync(
        self,
        query: str,
        kb_name: str,
        *,
        top_k: int,
        document_keys: list[str] | None,
        citation_numberer: Callable[[], int] | None = None,
    ) -> dict[str, Any]:
        empty = {
            "query": query,
            "answer": "",
            "content": "",
            "provider": PROVIDER,
            "sources": [],
        }
        if not str(query or "").strip() or top_k <= 0 or document_keys == []:
            return empty
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        storage_dir = self._fulltext_index_version(kb_dir)
        if storage_dir is None:
            return empty
        try:
            rows = storage.search_database(
                storage.database_path(storage_dir),
                query,
                top_k=top_k,
                document_keys=document_keys,
                doc_weights=doc_multipliers(
                    kb_dir, kb_base_dir=Path(self.kb_base_dir), kb_name=kb_name
                )
                or None,
            )
        except storage.FtsSchemaMismatch as exc:
            message = f"{exc} Rebuild this knowledge base to use the current tokenizer."
            self.logger.error("%s", message)
            return {
                **empty,
                "answer": message,
                "content": message,
                "error": message,
                "error_type": "needs_reindex",
                "needs_reindex": True,
            }
        except (storage.FtsStorageError, sqlite3.Error) as exc:
            message = f"fulltext_index search failed: {exc}"
            self.logger.exception("fulltext_index search failed for KB %s", kb_name)
            return {
                **empty,
                "answer": message,
                "content": message,
                "error": message,
                "error_type": "fts_query_failed",
            }
        if not rows:
            return empty
        source_fields = (
            "file_name",
            "document_key",
            "source_digest",
            "page",
            "page_label",
            "page_index",
            "section",
            "locator_kind",
            "block_ids",
            "snippet",
            "score",
        )
        sources = []
        for row in rows:
            source = {field: row[field] for field in source_fields}
            if "doc_weight" in row:  # Raw BM25 next to the weighted score
                source["bm25_raw"] = row["bm25_raw"]
                source["doc_weight"] = row["doc_weight"]
            if row["page_source"] is not None:
                source.update(
                    {
                        "page_source": row["page_source"],
                        "alignment_score": row["alignment_score"],
                        "alignment_method": row["alignment_method"],
                    }
                )
            sources.append(source)
        content_parts = []
        for source, row in zip(sources, rows, strict=True):
            if row["locator_kind"] == "page":
                label = f"page {row['page']}"
            else:
                label = f"section {row['section'] or row['file_name']}"
            prefix = ""
            if citation_numberer is not None:
                # Per-call 1..k; the turn ledger rewrites it in collect order.
                source["n"] = citation_numberer()
                prefix = f"[{source['n']}] "
            content_parts.append(f"{prefix}[{row['file_name']} · {label}]\n{row['content']}")
        content = "\n\n".join(content_parts)
        return {
            "query": query,
            "answer": content,
            "content": content,
            "provider": PROVIDER,
            "sources": sources,
        }

    async def search(self, query: str, kb_name: str, **kwargs: Any) -> dict[str, Any]:
        top_k = kwargs.get("top_k") or 5
        try:
            top_k = max(1, min(int(top_k), 50))
        except (TypeError, ValueError):
            top_k = 5
        document_keys = kwargs.get("document_keys")
        if document_keys is not None:
            document_keys = [str(key) for key in document_keys]
        return await asyncio.to_thread(
            self._search_sync,
            query,
            kb_name,
            top_k=top_k,
            document_keys=document_keys,
            citation_numberer=kwargs.get("citation_numberer"),
        )

    def _delete_sync(self, kb_name: str) -> bool:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        with self._write_scope(kb_dir):
            if not kb_dir.exists():
                return False
            shutil.rmtree(kb_dir)
            return True

    async def delete(self, kb_name: str, **_: Any) -> bool:
        return await asyncio.to_thread(self._delete_sync, kb_name)

    @staticmethod
    def _remove_catalog_document(storage_dir: Path, document_key: str) -> bool:
        target = storage_dir / "source_pages.json"
        if not target.is_file():
            return False
        payload = json.loads(target.read_text(encoding="utf-8"))
        pages = payload.get("pages") if isinstance(payload, dict) else None
        if not isinstance(pages, list):
            raise ValueError("source_pages.json is invalid; the original file was preserved.")
        kept = [
            page
            for page in pages
            if not (
                isinstance(page, dict)
                and page.get("document_key") == document_key
            )
        ]
        if len(kept) == len(pages):
            return False
        atomic_write_json(
            target,
            {
                "schema_version": payload.get("schema_version", 1),
                "pages": kept,
            },
        )
        return True

    def _remove_document_sync(self, kb_name: str, document_key: str) -> bool:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        with self._write_scope(kb_dir):
            storage_dir = self._fulltext_index_version(kb_dir)
            if storage_dir is None:
                return False
            return self._remove_from_index(storage_dir, document_key)

    def _remove_from_index(self, storage_dir: Path, document_key: str) -> bool:
        db_path = storage.database_path(storage_dir)
        if not storage.schema_is_current(db_path):
            raise storage.NeedsReindexError(
                f"full-text index schema for {storage_dir.name} is outdated "
                f"(expected {storage.SCHEMA_VERSION}); rebuild this knowledge base."
            )
        connection = storage.connect_database(db_path)
        try:
            try:
                storage.assert_current_schema(connection)
            except storage.FtsSchemaMismatch as exc:
                raise storage.NeedsReindexError(str(exc)) from exc
            with connection:
                removed = storage.delete_document(connection, document_key)
                if removed:
                    storage.optimize(connection)
        finally:
            connection.close()
        catalog_removed = self._remove_catalog_document(storage_dir, document_key)
        if document_key in storage.read_parse_signatures(storage_dir):
            storage.write_parse_signatures(
                storage_dir, {}, replaced=[document_key], merge=True
            )
        if removed or catalog_removed:
            meta = self._read_meta(storage_dir / "meta.json") or {}
            if isinstance(meta.get("catalog_missing"), list):
                storage.LocatorSchema.write_metadata(
                    storage_dir,
                    catalog_missing=self._merged_catalog_missing(
                        storage_dir, [document_key], []
                    ),
                )
            else:
                storage.write_meta(storage_dir)
        return bool(removed or catalog_removed)

    async def remove_document(self, kb_name: str, document_key: str) -> bool:
        """Remove one source from chunks, FTS, and the physical-page catalog."""
        return await asyncio.to_thread(self._remove_document_sync, kb_name, document_key)


__all__ = ["FulltextIndexCacheMiss", "FulltextIndexNeedsMineruParse", "FulltextIndex", "FulltextIndexTextLost"]
