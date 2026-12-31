"""Hybrid KB recall with independent JEV figure retrieval and fulltext_index lifecycle."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import hashlib
import logging
import os
from pathlib import Path
import sqlite3
import time
from typing import Any, Literal, Mapping
from uuid import uuid4

from deeptutor.knowledge.document_registry import (
    document_id_for_path,
    ensure_library_label,
    register_library_document,
)
from deeptutor.knowledge.textless import forget_hashes
from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.library_search_client import (
    from_env as library_search_client,
)
from deeptutor.services.rag.library_search_readers import (
    ServiceVisualBlockReader,
    has_library_identity,
    read_documents_passages,
    read_library_statuses,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.source_pages import (
    parse_artifacts_dir,
    parse_artifacts_lock,
    persist_page_catalog,
    remove_page_catalog_documents,
)

from .chunk_types import ChunkIdentity
from .config import (
    CONCEPT_RESERVED_MAX,
    LibrarySearchConfig,
)
from .coverage import LibrarySearchCoverageError, audit_kb_coverage
from .discipline_filter import (
    classify_question,
    kb_purpose,
    load_discipline_index,
)
from .discipline_scope import BookLabels, GivenDiscipline, ScopeCatalog
from .document_language import DocumentLanguageCache
from .figure_refs import ChunkRefReader
from .figure_vision import (
    FigureVisionAssetLoader,
    FigureVisionRequestBuilder,
)
from .figures import (
    CANDIDATES_MODE,
    STEP_FIGURE_CAP,
    WHOLE_QUESTION_FIGURE_CAP,
    FigureCandidate,
    FigureCandidateBuilder,
    FigureResultPresenter,
    achoose_figures,
    coarse_candidates,
    resolve_discipline_route,
    with_forced_from_universe,
)
from .intent import ChunkType, IntentError, RetrievalIntent
from .judge import (
    JevJudge,
)
from .lanes import (
    ExpanderLaneAdapter,
    JudgeLedger,
    LaneQueryWriter,
    LLMLaneQueryWriter,
    SourceLaneQueryWriter,
)
from .position import ExerciseHeaderLocator, attach_exercise_headers
from .query_expander import (
    QueryExpander,
)
from .row_scope import RowScope
from .writer_llm import DeepSeekResponsesClient

PROVIDER = storage.PROVIDER


class _FigureDeadline(Exception):
    """The figure judgement ran out of time (reported as skipped)."""


class _FigureJudgeState:
    """JEV accounting across the figure judge calls of one selection."""

    def __init__(self) -> None:
        self.calls = 0
        self.requests = 0
        self.image_fallbacks = 0
        self.reason: str | None = None
        self.raw: list[float | None] = []


_DOCUMENT_LANGUAGE_CACHES: dict[str, DocumentLanguageCache] = {}
_COVERAGE_ERRORS = {
    "missing_index": "fts_index_missing",
    "partial": "fts_coverage_incomplete",
    "schema_mismatch": "fts_schema_mismatch",
    "unsupported_layout": "fts_unsupported_layout",
}


def _generation_from_query_sources(sources: set[str]) -> str:
    if "llm" in sources:
        return "llm"
    if "frozen" in sources:
        return "frozen"
    return "fallback"


def _coverage_summary(coverage: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": str(coverage.get("status") or ""),
        "coverage_ratio": float(coverage.get("coverage_ratio") or 0.0),
        "source_documents": int(coverage.get("source_documents") or 0),
        "covered_documents": int(coverage.get("covered_documents") or 0),
        "missing_document_count": int(coverage.get("missing_document_count") or 0),
        "unsupported_document_count": int(coverage.get("unsupported_document_count") or 0),
        "unread_document_count": int(coverage.get("unread_document_count") or 0),
        "unread_documents": list(coverage.get("unread_documents") or []),
        "storage_dir": str(coverage.get("storage_dir") or ""),
    }


def _empty_result(
    query: str,
    *,
    retrieval: dict[str, Any] | None = None,
    requested_top_k: int | None = None,
    intent: RetrievalIntent | None = None,
) -> dict[str, Any]:
    payload = dict(retrieval or {})
    payload.setdefault("requested_top_k", requested_top_k)
    payload.setdefault(
        "figure_selection",
        {"status": "skipped", "judge_requests": 0},
    )
    if intent is not None:
        payload.setdefault("intent", intent.to_public())
        payload.setdefault(
            "type_stats",
            {"cache_hits": 0, "judged": 0, "missing": 0},
        )
    return {
        "query": query,
        "answer": "",
        "content": "",
        "provider": PROVIDER,
        "sources": [],
        "figures": [],
        "figure_candidates_count": 0,
        "retrieval": payload,
    }


def _error_result(
    query: str,
    *,
    error_type: str,
    message: str,
    coverage: dict[str, Any],
    needs_reindex: bool,
    retrieval: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    requested_top_k: int | None = None,
    intent: RetrievalIntent | None = None,
) -> dict[str, Any]:
    retrieval_payload = dict(
        retrieval
        or {
            "rounds": 0,
            "queries": [],
            "query_generation": "fallback",
            "candidate_count": 0,
            "returned_count": 0,
            "qgate": {"status": "unavailable", "max_score": None, "threshold": 0.0},
            "calibration": "unavailable",
            "coverage": _coverage_summary(coverage),
            "degraded": True,
            "warnings": warnings or [],
        }
    )
    retrieval_payload.setdefault("requested_top_k", requested_top_k)
    if intent is not None:
        retrieval_payload.setdefault("intent", intent.to_public())
        qgate = dict(retrieval_payload.get("qgate") or {})
        qgate.setdefault("required_types", list(intent.required_types))
        qgate.setdefault("qualified_max_score", None)
        retrieval_payload["qgate"] = qgate
    retrieval_payload.setdefault("lanes", [])
    retrieval_payload.setdefault("missing_languages", [])
    retrieval_payload.setdefault("omitted_languages", [])
    retrieval_payload.setdefault("early_finish", False)
    retrieval_payload.setdefault(
        "figure_selection",
        {"status": "skipped", "judge_requests": 0},
    )
    return {
        "query": query,
        "answer": message,
        "content": message,
        "provider": PROVIDER,
        "sources": [],
        "figures": [],
        "figure_candidates_count": 0,
        "error": message,
        "error_type": error_type,
        "needs_reindex": bool(needs_reindex),
        "coverage": coverage,
        "retrieval": retrieval_payload,
    }


class LibrarySearchPipeline:
    """A query layer over ``fulltext_index``; lifecycle/index writes are delegated."""

    FIGURE_SELECTION_MIN_REMAINING_SECONDS = 1.0
    # Figures use the top of the text ranking, before the requested top-k cut.
    FIGURE_POOL_SIZE = 20
    # FTS queries executed per concept and the returned-seat floor.
    CONCEPT_QUERY_LIMIT = 4
    CONCEPT_MIN_SEATS = 3
    # JEV requests kept free for figure selection.
    FIGURE_REQUEST_RESERVE = 2
    # Position candidates reserved in the unified pool.
    POSITION_RESERVED_MAX = 8
    # Concept plans whose concepts join the pool and keep top-k seats.
    CONCEPT_ACTIVE_STATUSES = frozenset({"used", "fallback_split"})

    def __init__(
        self,
        kb_base_dir: str | None = None,
        *,
        config: LibrarySearchConfig | None = None,
        expander: QueryExpander | None = None,
        lane_writers: Mapping[str, LaneQueryWriter] | None = None,
        judge: Any | None = None,
        fts_pipeline: FulltextIndex | None = None,
        concept_client: Any | None = None,
        discipline_classifier: Any | None = None,
    ) -> None:
        self.logger = logging.getLogger(__name__)
        self.kb_base_dir = str(kb_base_dir) if kb_base_dir else ""
        self._config = config
        self._expander = expander
        self._lane_writers = dict(lane_writers or {})
        self._judge = judge
        self._fts = fts_pipeline or FulltextIndex(self.kb_base_dir or None)
        self._concept_client = concept_client
        # Optional ``async (question, known_disciplines) -> list[str] | None`` (tests).
        self._discipline_classifier = discipline_classifier
        # Document language per (document_key, source_digest), one
        # cache per index directory, shared by pipeline instances in this process.
        self._document_languages = _DOCUMENT_LANGUAGE_CACHES

    # ---- lifecycle -----------------------------------------------------

    def _prepared_documents(
        self, kb_name: str, file_paths: list[str], *, skip_unreadable: bool
    ) -> tuple[dict[str, list[dict[str, Any]]], list[Any], list[Any], set[str]]:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        catalog_documents, chunks, accepted, visuals = self._fts._load_chunks(
            file_paths,
            kb_dir,
            **self._fts._policy_args(kb_name),
            skip_unreadable=skip_unreadable,
        )
        chunks, _ = self._fts._with_section_titles(chunks)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for chunk in chunks:
            grouped.setdefault(str(chunk["document_key"]), []).append(chunk)
        return (
            grouped,
            visuals,
            catalog_documents,
            {self._fts._document_key(Path(path), kb_dir) for path in accepted},
        )

    @staticmethod
    def _figure_inputs(visuals: list[Any], kb_dir: Path) -> list[dict[str, Any]]:
        from deeptutor.services.rag.tm_blocks import TmVisualAssetPublisher

        records = TmVisualAssetPublisher(kb_dir).publish(visuals)
        figures = []
        for record in records:
            labels = [
                {
                    "kind": str(item.get("kind") or "figure"),
                    "label_key": str(item.get("label") or ""),
                    "label_display": str(item.get("display") or item.get("label") or ""),
                    "occurrence": index,
                }
                for index, item in enumerate(record.get("figure_references") or [])
            ]
            figures.append(
                {
                    "asset_id": str(record["asset_id"]),
                    "source_document_key": document_id_for_path(
                        kb_dir / "metadata.json", str(record["source_path"])
                    ),
                    "caption": str(record.get("caption") or ""),
                    "page_index": record.get("page_index"),
                    "page": record.get("page_number"),
                    "block_id": record.get("block_id"),
                    "source_digest": str(record.get("source_hash") or ""),
                    "file_name": str(record.get("file_name") or ""),
                    "parser_signature": str(record.get("parser_signature") or ""),
                    "block_order": int(record.get("block_order") or 0),
                    "kind": str(record.get("kind") or "image"),
                    "page_context": str(record.get("context") or ""),
                    "bbox": record.get("bbox"),
                    "image_sha256": str(record.get("image_sha256") or ""),
                    "mime_type": str(record.get("mime_type") or ""),
                    "size": int(record.get("size") or 0),
                    "figure_label_display": record.get("figure_label"),
                    "labels": labels,
                    "extras": {
                        "bound_caption": str(record.get("bound_caption") or ""),
                        "caption_source": str(record.get("caption_source") or ""),
                        "bind_side": str(record.get("bind_side") or ""),
                        "bind_gap": record.get("bind_gap"),
                        "bind_panel": bool(record.get("bind_panel")),
                        "bind_caption_block_id": str(record.get("bind_caption_block_id") or ""),
                        "front_matter": bool(record.get("front_matter")),
                        "weak_candidate": bool(record.get("weak_candidate")),
                    },
                }
            )
        return figures

    @staticmethod
    def _passages(local_key: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        passages = []
        for ordinal, row in enumerate(rows):
            digest = str(row.get("source_digest") or "")
            passages.append(
                {
                    "chunk_id": str(uuid4()),
                    "text": str(row.get("content") or ""),
                    "search_view": str(row.get("search_view") or "")
                    or str(row.get("content") or ""),
                    "page_index": row.get("page_index"),
                    "source_digest": digest,
                    "file_name": str(row.get("file_name") or Path(local_key).name),
                    "page": row.get("page"),
                    "page_label": row.get("page_label"),
                    "locator_kind": str(row.get("locator_kind") or "page"),
                    "block_ids": list(row.get("block_ids") or []),
                    "page_source": row.get("page_source"),
                    "alignment_score": row.get("alignment_score"),
                    "alignment_method": row.get("alignment_method"),
                    "reference_text": str(row.get("reference_text") or ""),
                    "section": row.get("section"),
                    "ordinal": ordinal,
                    "metadata": {},
                }
            )
        return passages

    async def _write_prepared(
        self,
        kb_name: str,
        grouped: dict[str, list[dict[str, Any]]],
        visuals: list[Any],
        catalog_documents: list[Any],
    ) -> bool:
        client = library_search_client()
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        library_id = ensure_library_label(kb_dir / "metadata.json")
        written: list[str] = []
        document_ids = {
            path_key: register_library_document(kb_dir / "metadata.json", path_key)[1]
            for path_key in grouped
        }
        figures = self._figure_inputs(visuals, kb_dir)
        try:
            for path_key, rows in grouped.items():
                document_id = document_ids[path_key]
                passages = self._passages(path_key, rows)
                await client.add_document(
                    {
                        "schema_version": "lib.add_document.v1",
                        "library_id": library_id,
                        "document_key": document_id,
                        "vector_enabled": bool(self.kb_base_dir)
                        and kb_purpose(self.kb_base_dir, kb_name) == "textbook",
                        "passages": passages,
                        "figures": [
                            {
                                key: value
                                for key, value in figure.items()
                                if key != "source_document_key"
                            }
                            for figure in figures
                            if figure["source_document_key"] == document_id
                        ],
                    }
                )
                written.append(document_id)
        except Exception:
            for document_key in written:
                try:
                    await client.remove_document(
                        {
                            "schema_version": "lib.remove_document.v1",
                            "library_id": library_id,
                            "document_key": document_key,
                        }
                    )
                except Exception:
                    self.logger.exception("Could not compensate a partial library write")
            raise
        parse_dir = parse_artifacts_dir(kb_dir)
        parse_dir.mkdir(parents=True, exist_ok=True)
        signatures = {
            document_ids[key]: self._fts._parse_records[key]
            for key in grouped
            if key in self._fts._parse_records
        }
        page_documents = []
        for document in catalog_documents:
            metadata = dict(getattr(document, "metadata", {}))
            path_key = str(metadata.get("document_key") or "")
            if path_key in document_ids:
                metadata["document_key"] = document_ids[path_key]
                document.metadata = metadata
            page_documents.append(document)
        from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
            write_parse_signatures,
        )

        with parse_artifacts_lock(parse_dir):
            replaced = set(document_ids.values())
            write_parse_signatures(parse_dir, signatures, replaced=replaced, merge=True)
            persist_page_catalog(page_documents, parse_dir, replaced=replaced)
        return True

    async def _prepare_and_write(
        self,
        kb_name: str,
        file_paths: list[str],
        *,
        operation: Literal["initialize", "add_documents"],
        indexed_file_callback: Any | None = None,
        read_failure_callback: Any | None = None,
    ) -> bool:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        grouped, visuals, catalog_documents, prepared = await asyncio.to_thread(
            self._prepared_documents,
            kb_name,
            list(file_paths),
            skip_unreadable=True,
        )
        self._fts._record_textless(kb_dir)
        expected = {self._fts._document_key(Path(path), kb_dir) for path in file_paths}
        coverage = audit_kb_coverage(
            kb_dir,
            expected=expected,
            prepared_document_keys=prepared,
        )
        explained = self._fts.unreadable_keys | self._fts._textless_keys
        if set(coverage["missing_document_keys"]) - explained:
            raise LibrarySearchCoverageError(coverage)
        unreadable = list(self._fts._unreadable.values())
        if read_failure_callback is not None:
            for path, error in unreadable:
                read_failure_callback(str(path), error)
        textless = expected & self._fts._textless_keys
        # A textless replacement must stop serving the previous text before it can be retried.
        for document_key in textless:
            await self.remove_document(kb_name, document_key)
        forget_hashes(kb_dir, textless)
        if not grouped:
            # Reader failures must retain their original cause when no file was readable.
            if unreadable and not textless:
                raise unreadable[0][1]
            # Empty service documents keep readiness authoritative even for a library of scans.
            if textless:
                client = library_search_client()
                library_id = ensure_library_label(kb_dir / "metadata.json")
                for path in file_paths:
                    document_key = self._fts._document_key(Path(path), kb_dir)
                    if document_key not in textless:
                        continue
                    _, service_document_id = register_library_document(
                        kb_dir / "metadata.json", document_key
                    )
                    await client.add_document(
                        {
                            "schema_version": "lib.add_document.v1",
                            "library_id": library_id,
                            "document_key": service_document_id,
                            "vector_enabled": False,
                            "passages": [],
                            "figures": [],
                        }
                    )
                if operation == "initialize":
                    return True
                # Recognition callers need the parser error to distinguish an unsuccessful retry.
                if self._fts._empty_pdf_error is not None:
                    raise self._fts._empty_pdf_error
                # An add receipt must not make a textless file count as successfully indexed.
                return False
            raise ValueError("No searchable content was found for the full-text index.")
        # Readable files remain usable when other files in the same batch could not be read.
        success = await self._write_prepared(kb_name, grouped, visuals, catalog_documents)
        if success and indexed_file_callback is not None:
            indexed_file_callback(
                [
                    path
                    for path in file_paths
                    if self._fts._document_key(Path(path), kb_dir) in prepared
                ]
            )
        return success

    async def initialize(self, kb_name: str, file_paths: list[str], **kwargs: Any) -> bool:
        return await self._prepare_and_write(
            kb_name,
            list(file_paths),
            operation="initialize",
            indexed_file_callback=kwargs.get("indexed_file_callback"),
            read_failure_callback=kwargs.get("read_failure_callback"),
        )

    async def add_documents(self, kb_name: str, file_paths: list[str], **kwargs: Any) -> bool:
        return await self._prepare_and_write(
            kb_name,
            list(file_paths),
            operation="add_documents",
            indexed_file_callback=kwargs.get("indexed_file_callback"),
            read_failure_callback=kwargs.get("read_failure_callback"),
        )

    async def delete(self, kb_name: str, **kwargs: Any) -> bool:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        await library_search_client().remove_document(
            {
                "schema_version": "lib.remove_document.v1",
                "library_id": ensure_library_label(kb_dir / "metadata.json"),
                "document_key": None,
            }
        )
        parse_dir = parse_artifacts_dir(kb_dir)
        with parse_artifacts_lock(parse_dir):
            for name in ("parse_signatures.json", "source_pages.json"):
                (parse_dir / name).unlink(missing_ok=True)
        return True

    async def remove_document(self, kb_name: str, document_key: str) -> bool:
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        try:
            stored_document_id = document_id_for_path(kb_dir / "metadata.json", document_key)
        except KeyError:
            return True
        from deeptutor.services.rag.library_search_client import LibrarySearchServiceError

        try:
            await library_search_client().remove_document(
                {
                    "schema_version": "lib.remove_document.v1",
                    "library_id": ensure_library_label(kb_dir / "metadata.json"),
                    "document_key": stored_document_id,
                }
            )
        except LibrarySearchServiceError as error:
            # A library whose first file failed parsing has never been added to the service.
            if error.code != "library_not_found":
                raise
        parse_dir = parse_artifacts_dir(kb_dir)
        from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import (
            write_parse_signatures,
        )

        with parse_artifacts_lock(parse_dir):
            write_parse_signatures(parse_dir, {}, replaced={stored_document_id}, merge=True)
            remove_page_catalog_documents({stored_document_id}, parse_dir)
        return True

    # ---- search plumbing ----------------------------------------------

    def _configure(self) -> LibrarySearchConfig:
        return self._config or LibrarySearchConfig.from_env()

    def _lane_writer_map(
        self,
        config: LibrarySearchConfig,
    ) -> tuple[dict[str, LaneQueryWriter], list[str]]:
        writer_warnings: list[str] = []
        if config.query_provider not in {"deepseek", "deeptutor"}:
            writer_warnings.append("writer_provider_invalid")
        if config.query_reasoning_effort not in {"none", "low", "high", "max"}:
            writer_warnings.append("writer_effort_invalid")
        if writer_warnings:
            return (
                {
                    "zh": SourceLaneQueryWriter("zh"),
                    "en": SourceLaneQueryWriter("en"),
                },
                writer_warnings,
            )
        if self._expander is not None:
            adapter = ExpanderLaneAdapter(self._expander, config)
            return {
                "zh": adapter.for_language("zh"),
                "en": adapter.for_language("en"),
            }, []
        if self._lane_writers:
            return dict(self._lane_writers), []
        api_key = config.deepseek_api_key(os.environ)
        task_configured = False
        try:
            from deeptutor.services.model_selection.tasks import (
                TaskKind,
                task_service_configured,
            )

            task_configured = task_service_configured(kind=TaskKind.RETRIEVAL_QUERY_WRITER)
        except Exception:
            task_configured = False
        if not task_configured and not self._writer_fallback_ready(config, api_key):
            return (
                {
                    "zh": SourceLaneQueryWriter("zh"),
                    "en": SourceLaneQueryWriter("en"),
                },
                ["writer_unconfigured"],
            )
        client = DeepSeekResponsesClient(
            api_key,
            base_url=config.query_base_url,
            model=config.query_model,
            reasoning_effort=config.query_reasoning_effort,
            timeout=config.query_timeout_seconds,
            fallback=config.query_provider,
        )
        return (
            {
                "zh": LLMLaneQueryWriter("zh", config, client),
                "en": LLMLaneQueryWriter("en", config, client),
            },
            [],
        )

    def _writer_fallback_ready(self, config: LibrarySearchConfig, api_key: str) -> bool:
        """Whether the mode the writer falls back to has somewhere to send a prompt.

        ``deeptutor`` has always run on the app's main LLM, so it needs that configuration rather
        than a DeepSeek key; ``deepseek`` is the direct client and needs its key.
        """
        if config.query_provider != "deeptutor":
            return bool(api_key)
        try:
            from deeptutor.services.llm import get_llm_client

            get_llm_client()
        except Exception:
            return False
        return True

    def _concept_client_for(
        self,
        writers: Mapping[str, LaneQueryWriter],
    ) -> Any | None:
        """Injected client, else the LLM client this pipeline built."""
        if self._concept_client is not None:
            return self._concept_client
        if self._expander is not None or self._lane_writers:
            return None
        for writer in writers.values():
            if isinstance(writer, LLMLaneQueryWriter):
                return writer.llm_client
        return None

    def _discipline_enabled(self, config: LibrarySearchConfig, kb_name: str) -> bool:
        """Discipline filter switch: ``on``/``off`` as set, ``auto`` = knowledge bases of purpose textbook."""
        if config.discipline_filter != "auto":
            return config.discipline_filter == "on"
        return bool(self.kb_base_dir) and kb_purpose(self.kb_base_dir, kb_name) == "textbook"

    def _scope_setup(
        self,
        config: LibrarySearchConfig,
        kb_name: str,
        document_keys: list[str] | None,
        given: GivenDiscipline | None = None,
    ) -> tuple[ScopeCatalog | None, str]:
        """The book catalog the lanes choose a discipline scope from, and a status.

        Status ``off`` (switch), ``book_scope`` (an explicit book scope wins) or ``unavailable`` (the KB's
        books have no labels a scope could use) come without a catalog; ``on`` comes with one. A single
        label group is usable when a decided given discipline names a main discipline: book fit then
        still has a course to judge against.
        """
        if not self._discipline_enabled(config, kb_name):
            return None, "off"
        if document_keys:
            return None, "book_scope"
        catalog = ScopeCatalog(BookLabels.load(resolve_kb_dir(self.kb_base_dir, kb_name)))
        if not catalog.usable(given):
            return None, "unavailable"
        return catalog, "on"

    def _judge_client(self, config: LibrarySearchConfig) -> Any:
        if self._judge is not None:
            return self._judge
        return JevJudge(config)

    @staticmethod
    def _candidate_key(row: dict[str, Any]) -> tuple[str, str, Any, Any, str]:
        content = str(row.get("content") or "")
        page_index = row.get("page_index")
        if row.get("locator_kind") == "section":
            page_index = None
        return (
            str(row.get("document_key") or ""),
            str(row.get("locator_kind") or ""),
            page_index,
            row.get("section"),
            hashlib.sha256(content.encode("utf-8", "replace")).hexdigest(),
        )

    @staticmethod
    def _raw_score_fields(row: Mapping[str, Any]) -> dict[str, Any]:
        """The unweighted BM25 and the document weight beside the weighted score."""
        weight = float(row["doc_weight"])
        bm25 = float(row.get("bm25_score") or 0.0)
        return {
            "bm25_raw": round(bm25 / weight, 6) if weight else None,
            "doc_weight": weight,
        }

    @staticmethod
    def _as_candidate(row: dict[str, Any], query_variant: str) -> dict[str, Any]:
        bm25 = float(row.get("score") or 0.0)
        block_ids = row.get("block_ids")
        if not isinstance(block_ids, list):
            block_ids = []
        candidate = dict(row)
        candidate.update(
            {
                "bm25_score": bm25,
                "score": LibrarySearchPipeline._number(row.get("score")),
                "block_ids": [str(value) for value in block_ids],
                "query_variant": query_variant,
                "_query_variants": [query_variant],
                "_query_languages": [],
                "_query_language_sources": {},
                "_first_index": 0,
            }
        )
        candidate["_key"] = LibrarySearchPipeline._candidate_key(candidate)
        candidate.setdefault("chunk_id", ChunkIdentity.of(candidate)[0])
        return candidate

    @staticmethod
    def _number(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _concept_trace(
        self,
        concept_state: dict[str, Any],
        fragment_stats: dict[str, int],
        config: LibrarySearchConfig,
    ) -> tuple[dict[str, Any] | None, dict[str, int] | None]:
        """``(concept_seats, fragment_merge)`` trace blocks of a question with a concept plan.

        Present whenever the plan was active or skipped for budget (zeros when the pool step did not run);
        both ``None`` for a question without a plan. The two blocks are independent of each other.
        """
        status = concept_state["plan"].status
        if status not in self.CONCEPT_ACTIVE_STATUSES and status != "budget_skipped":
            return None, None
        seats = concept_state.get("seats") or {
            "queries": 0,
            "depth": int(config.concept_reserved_rows),
            "ratio": float(config.concept_reserve_ratio),
            "reserved": 0,
            "cap": int(CONCEPT_RESERVED_MAX),
            "cap_hit": False,
        }
        return seats, {
            "candidates": int(fragment_stats.get("candidates", 0)),
            "merged": int(fragment_stats.get("merged", 0)),
            "reverted_budget": int(fragment_stats.get("reverted_budget", 0)),
            "extra_requests": int(fragment_stats.get("extra_requests", 0)),
        }

    @staticmethod
    def _attach_section_headers(storage_dir: Path, selected: list[dict[str, Any]]) -> None:
        """Set ``exercise_section_header`` on the returned exercise rows that lack a heading.

        Reads the index only for the returned rows; no JEV call, no extra source. A failed read
        leaves the rows without headers.
        """
        if not selected:
            return
        by_document: dict[str, list[dict[str, Any]]] = {}
        for candidate in selected:
            key = str(candidate.get("document_key") or "")
            if key:
                by_document.setdefault(key, [])
        id_by_path = {
            path: document_id_for_path(storage_dir / "metadata.json", path) for path in by_document
        }
        all_rows = read_documents_passages(storage_dir, list(id_by_path.values()))
        lookup_rows = [
            {**candidate, "document_key": id_by_path[str(candidate["document_key"])]}
            for candidate in selected
        ]
        attach_exercise_headers(all_rows, lookup_rows)
        for candidate, lookup in zip(selected, lookup_rows, strict=True):
            if lookup.get("exercise_section_header"):
                candidate["exercise_section_header"] = lookup["exercise_section_header"]

    @classmethod
    def _public_concept_coverage(
        cls,
        concept_plan: Any,
        concept_of: Mapping[tuple[Any, ...], str],
        candidates: Any,
        selected: Any,
        gate: Any = None,
        config: Any = None,
        coverage: Any = None,
    ) -> list[dict[str, Any]] | None:
        """Count returned rows and their rerank matches in active-plan order.

        Literal concept/alias matches supply membership; an explicit label or legacy
        owner map is also accepted. ``qualified`` counts returned rows meeting the
        web fallback threshold; ``covered`` means that count is nonzero. The legacy
        positional arguments remain accepted without consulting JEV flags or state.
        """
        from deeptutor.services.rag.pipelines.library_search.web_fallback_config import (
            WebFallbackConfig,
        )

        if concept_plan is None or concept_plan.status not in cls.CONCEPT_ACTIVE_STATUSES:
            return None
        concepts = list(dict.fromkeys(concept_plan.concepts))
        returned = dict.fromkeys(concepts, 0)
        qualified = dict.fromkeys(concepts, 0)
        threshold = WebFallbackConfig.from_env().web_threshold
        for row in selected:
            if "_concepts" in row:
                owners = row["_concepts"]
            elif "concept" in row:
                owners = (row["concept"],)
            else:
                owner = concept_of.get(row.get("_key"))
                owners = (owner,)
            score = cls._number(row.get("score"))
            for concept in dict.fromkeys(owners):
                if concept in returned:
                    returned[concept] += 1
                    if score is not None and score >= threshold:
                        qualified[concept] += 1
        return [
            {
                "concept": concept,
                "qualified": qualified[concept],
                "returned": returned[concept],
                "covered": qualified[concept] > 0,
            }
            for concept in concepts
        ]

    def _source(self, candidate: dict[str, Any]) -> dict[str, Any]:
        text = str(candidate.get("content") or "")
        # An exercise row without a heading of its own carries its section's
        # start heading as one line before its text (no extra source, no extra JEV call).
        header = str(candidate.get("exercise_section_header") or "").replace("\n", " ").strip()
        header = header[: ExerciseHeaderLocator.HEADER_CHARS]
        if header and header not in text:
            text = f"{header}\n{text}"
        else:
            header = ""
        digest = str(candidate.get("chunk_id") or ChunkIdentity.of(candidate)[0])
        relevance = self._number(candidate.get("score"))
        bm25 = float(candidate.get("bm25_score") or 0.0)
        chunk_types = [
            str(label) for label in candidate.get("chunk_types") or [] if ChunkType.is_valid(label)
        ]
        snippet = str(candidate.get("snippet") or "")
        if not snippet and text:
            snippet = " ".join(text.split())[:240]
        source = {
            "file_name": str(candidate.get("file_name") or candidate.get("document_key") or ""),
            "title": str(candidate.get("file_name") or candidate.get("document_key") or ""),
            "content": snippet,
            "text": text,
            "snippet": snippet,
            "source": str(candidate.get("document_key") or ""),
            "page": candidate.get("page"),
            "page_index": candidate.get("page_index"),
            "page_label": candidate.get("page_label"),
            "section": candidate.get("section"),
            "locator_kind": str(candidate.get("locator_kind") or ""),
            "document_id": candidate.get("document_id"),
            "document_key": str(candidate.get("document_key") or ""),
            "source_digest": str(candidate.get("source_digest") or ""),
            "chunk_id": digest,
            "chunk_types": chunk_types,
            "chunk_type": chunk_types[0] if chunk_types else None,
            "block_ids": list(candidate.get("block_ids") or []),
            "reference_text": str(candidate.get("reference_text") or ""),
            "bm25_score": round(bm25, 6),
            "score": relevance,
            "query_variant": str(candidate.get("query_variant") or ""),
            "query_variants": list(candidate.get("_query_variants") or []),
            "query_languages": list(candidate.get("_query_languages") or []),
            "query_language_sources": {
                str(key): list(value)
                for key, value in dict(candidate.get("_query_language_sources") or {}).items()
            },
            "neighbor_of": candidate.get("neighbor_of"),
            # None when the row has no exercise section header (no empty string).
            "section_header": header or None,
        }
        visual_asset_ids = candidate.get("visual_asset_ids") or []
        if visual_asset_ids:
            source["visual_asset_id"] = str(visual_asset_ids[0])
        if candidate.get("merged_neighbour"):
            # JEV read this chunk with the named next chunk appended.
            source["merged_neighbour"] = candidate["merged_neighbour"]
        if candidate.get("doc_weight") is not None:
            source.update(self._raw_score_fields(candidate))
        if candidate.get("backfill"):
            source["backfill"] = True  # Outside the question's discipline
        if candidate.get("rank_weight") is not None:
            # Ordering weight of a book in scope only through an extra label (not on the wire).
            source["rank_weight"] = candidate["rank_weight"]
        if candidate.get("window_of"):
            # The window's member chunk ids and the union of their pages.
            source["window_of"] = list(candidate["window_of"])
            source["pages"] = list(candidate.get("window_pages") or [])
        if candidate.get("page_source") is not None:
            source.update(
                {
                    "page_source": candidate.get("page_source"),
                    "alignment_score": candidate.get("alignment_score"),
                    "alignment_method": candidate.get("alignment_method"),
                }
            )
        return source

    @staticmethod
    def _content_from_sources(
        sources: list[dict[str, Any]],
        *,
        next_number: Callable[[], int] | None = None,
    ) -> str:
        """Render the answer context from the returned rows.

        A chat turn hands in a per-call ``next_number`` counter, so each row is
        written as ``[i] <row>`` with ``i`` starting at 1 for this call. The
        turn ledger rewrites those local numbers to turn-global ones when the
        results are collected in prepared order. Callers that do not number
        turn rows leave it ``None`` and get the previous text byte for byte.
        """
        parts: list[str] = []
        for source in sources:
            if source.get("locator_kind") == "page":
                label = f"page {source.get('page')}"
            else:
                label = f"section {source.get('section') or source.get('title')}"
            marks: list[str] = []
            if source.get("backfill"):
                marks.append("[补位:非本学科]")
            if source.get("discipline_fallback"):
                # The whole pool was a fallback; do not let the writer read it as in-discipline.
                marks.append("[补位:学科不适配]")
            mark = f"{' '.join(marks)} " if marks else ""
            prefix = ""
            if next_number is not None:
                source["n"] = next_number()
                prefix = f"[{source['n']}] "
            parts.append(
                f"{prefix}{mark}[{source.get('title')} · {label}]\n{source.get('text', '')}"
            )
        return "\n\n".join(parts)

    @staticmethod
    def _figure_candidate_set(
        storage_dir: Path,
        sources: list[dict[str, Any]],
        exclude_asset_ids: Sequence[str] = (),
    ):
        reader = ServiceVisualBlockReader(storage_dir)
        return FigureCandidateBuilder().build(sources, reader, exclude_asset_ids)

    @staticmethod
    def _skipped_figures_result(
        *,
        candidates_count: int = 0,
        reason: str | None = None,
        judge_requests: int = 0,
        image_fallbacks: int | None = None,
    ) -> dict[str, Any]:
        """Return a skipped whole-question figure selection payload."""
        selection: dict[str, Any] = {
            "status": "skipped",
            "judge_requests": judge_requests,
        }
        if reason is not None:
            selection["reason"] = reason
        if image_fallbacks is not None:
            selection["image_fallbacks"] = image_fallbacks
        return {
            "figures": [],
            "figure_candidates_count": candidates_count,
            "figure_selection": selection,
            "warnings": [],
        }

    async def _retrieve_figures(
        self,
        *,
        query: str,
        storage_dir: Path,
        sources: list[dict[str, Any]],
        ledger: JudgeLedger,
        config: LibrarySearchConfig,
        deadline: float | None = None,
        kb_name: str | None = None,
        discipline_route: str | None = None,
        exclude_asset_ids: Sequence[str] = (),
    ) -> dict[str, Any]:
        """``discipline_route``: the question's classified route, or None
        when no classification is available (old route-free weak rule)."""
        image_mode = config.figure_selection_mode != "text"
        if not config.figure_retrieval:
            return self._skipped_figures_result()
        remaining = None if deadline is None else max(0.0, float(deadline) - time.monotonic())
        required = min(
            self.FIGURE_SELECTION_MIN_REMAINING_SECONDS,
            max(0.05, float(config.judge_timeout_seconds)),
        )
        if remaining is not None and remaining < required:
            return self._skipped_figures_result(reason="deadline")
        candidate_set = await asyncio.to_thread(
            self._figure_candidate_set,
            storage_dir,
            sources,
            exclude_asset_ids,
        )
        remaining = None if deadline is None else max(0.0, float(deadline) - time.monotonic())
        if remaining is not None and remaining < required:
            return self._skipped_figures_result(
                candidates_count=candidate_set.candidate_count,
                reason="deadline",
            )
        anchor = next(
            (
                source
                for source in sources
                if source.get("neighbor_of") is None
                and source.get("document_key")
                and source.get("source_digest")
            ),
            None,
        )
        # The whole-question anchor is the top-ranked source.
        anchor_text = FigureCandidateBuilder._reference_text(anchor) if anchor is not None else ""
        anchor_document_key = str(anchor.get("document_key") or "") if anchor else ""
        candidates = with_forced_from_universe(
            candidate_set,
            anchor_text=anchor_text,
            anchor_document_key=anchor_document_key,
        )
        if not candidates:
            return self._skipped_figures_result(
                candidates_count=candidate_set.candidate_count,
            )
        state = _FigureJudgeState()
        judge = self._figure_judge(
            ledger=ledger,
            config=config,
            query=query,
            kb_name=kb_name,
            deadline=deadline,
            required=required,
            state=state,
        )
        try:
            choice = await achoose_figures(
                route=discipline_route,
                anchor_candidates=candidates,
                anchor_text=anchor_text,
                anchor_document_key=anchor_document_key,
                judge=judge,
                threshold=config.figure_threshold,
                cap=WHOLE_QUESTION_FIGURE_CAP,
            )
        except _FigureDeadline:
            return self._skipped_figures_result(
                candidates_count=candidate_set.candidate_count,
                reason="deadline",
                judge_requests=state.requests,
                image_fallbacks=state.image_fallbacks if image_mode else None,
            )
        if state.calls == 0:
            # Every candidate was an icon or a small weak candidate.
            return self._skipped_figures_result(
                candidates_count=candidate_set.candidate_count,
                reason="filtered",
            )
        degraded = choice.status == "degraded"
        warnings: list[str] = list(choice.warnings)
        chosen_ids = {candidate.asset_id for candidate in choice.chosen}
        judged_batch, judged_scores = choice.judged[0]
        # Per-candidate judge probabilities (no caption text) for the harness.
        figure_scores = [
            {
                "document_key": getattr(candidate, "document_key", None),
                "page_index": getattr(candidate, "page_index", None),
                "block_id": getattr(candidate, "block_id", None),
                "origin": getattr(candidate, "origin", None),
                "figure_label": getattr(candidate, "figure_label", None),
                "probability": (
                    round(float(judged_scores[index]), 4)
                    if judged_scores is not None and judged_scores[index] is not None
                    else (
                        round(float(state.raw[index]), 4)
                        if index < len(state.raw) and state.raw[index] is not None
                        else None
                    )
                ),
                "chosen": candidate.asset_id in chosen_ids,
            }
            for index, candidate in enumerate(judged_batch)
        ]
        figures = FigureResultPresenter.present(choice.chosen)
        return {
            "figures": figures,
            "figure_candidates_count": candidate_set.candidate_count,
            "figure_selection": {
                "status": "degraded" if degraded else "ok",
                "judge_requests": state.requests,
                "candidate_scores": figure_scores,
                **({"image_fallbacks": state.image_fallbacks} if image_mode else {}),
                **(
                    {"reason": ("budget" if state.reason == "budget" else "unavailable")}
                    if degraded
                    else {}
                ),
            },
            "warnings": warnings,
        }

    def _figure_judge(
        self,
        *,
        ledger: JudgeLedger,
        config: LibrarySearchConfig,
        query: str,
        kb_name: str | None,
        deadline: float | None,
        required: float,
        state: "_FigureJudgeState",
    ):
        """One awaitable JEV figure judgement per candidate list.

        Returns aligned probabilities, or None when JEV gave no complete scores
        ("judge failed"); raises ``_FigureDeadline`` when time ran out.
        """
        image_mode = config.figure_selection_mode != "text"

        async def judge(candidates: list[FigureCandidate]) -> list[float | None] | None:
            state.calls += 1
            normalizer_fallbacks = 0
            vision_plan = None
            vision_fallbacks = 0
            if image_mode and candidates:
                if not kb_name:
                    normalizer_fallbacks = sum(
                        FigureVisionRequestBuilder.should_attach(
                            candidate,
                            config.figure_selection_mode,
                        )
                        for candidate in candidates
                    )
                else:
                    loader = FigureVisionAssetLoader(resolve_kb_dir(self.kb_base_dir, kb_name))
                    normalizer_fallbacks = await asyncio.to_thread(
                        FigureVisionRequestBuilder.prepare,
                        candidates,
                        mode=config.figure_selection_mode,
                        loader=loader,
                    )
                remaining = (
                    None if deadline is None else max(0.0, float(deadline) - time.monotonic())
                )
                if remaining is not None and remaining < required:
                    state.image_fallbacks = normalizer_fallbacks
                    raise _FigureDeadline
                vision_plan = FigureVisionRequestBuilder.build_plan(
                    query,
                    candidates,
                    mode=config.figure_selection_mode,
                    intent=ledger.intent,
                    model=config.jev_model,
                    normalizer_fallbacks=normalizer_fallbacks,
                )
                vision_fallbacks = (
                    int(vision_plan.image_fallbacks)
                    if vision_plan is not None
                    else normalizer_fallbacks
                )
            request_plan = (
                vision_plan if vision_plan is not None and vision_plan.has_assets else None
            )
            set_vision_plan = getattr(ledger.judge, "set_vision_plan", None)
            if set_vision_plan is not None:
                set_vision_plan(request_plan)
            before = ledger.requests_used
            judged = await ledger.select_figures(
                candidates,
                query=query,
                deadline=deadline,
            )
            state.requests += max(0, ledger.requests_used - before)
            image_fallbacks = (
                int(getattr(judged, "image_fallbacks", 0) or 0) if request_plan is not None else 0
            )
            if image_mode and request_plan is None:
                image_fallbacks = max(vision_fallbacks, normalizer_fallbacks)
            elif request_plan is not None and image_fallbacks == 0:
                image_fallbacks = vision_fallbacks
            state.image_fallbacks += image_fallbacks
            state.reason = judged.reason
            state.raw = list(getattr(judged, "probabilities", None) or [])
            if judged.reason == "deadline":
                raise _FigureDeadline
            if not bool(judged.complete):
                return None
            return list(judged.probabilities)

        return judge

    # ---- figure-only selection for one blueprint step ------------

    # Physical JEV requests per step call: anchor judgement plus one borrow judgement.
    STEP_FIGURE_REQUEST_BUDGET = 4

    async def _step_discipline(
        self,
        config: LibrarySearchConfig,
        kb_name: str,
        query: str,
    ) -> list[str]:
        """Classifier labels of the question ([] when unavailable or failed)."""
        index = load_discipline_index(resolve_kb_dir(self.kb_base_dir, kb_name))
        if not index:
            return []
        try:
            if self._discipline_classifier is not None:
                found = await asyncio.wait_for(
                    self._discipline_classifier(query, index),
                    timeout=config.query_timeout_seconds,
                )
            else:
                writers, _warnings = self._lane_writer_map(config)
                found, _usage = await classify_question(
                    self._concept_client_for(writers),
                    query,
                    index,
                    timeout=config.query_timeout_seconds,
                    **({"model": config.query_model} if config.query_model else {}),
                )
        except Exception as exc:  # noqa: BLE001 - a failed classifier means route "other"
            self.logger.debug("step discipline classification failed: %s", type(exc).__name__)
            return []
        return [str(name) for name in (found or []) if str(name) in index][:3]

    async def select_step_figures(
        self,
        *,
        kb_name: str,
        query: str,
        step_text: str,
        ref_chunk_ids: list[str],
        discipline_route: str | None = None,
        cap: int = STEP_FIGURE_CAP,
        mode: str = "select",
    ) -> dict[str, Any]:
        """Figures for one step: anchor book only, medicine may borrow.

        ``mode="candidates"`` returns the coarse candidates (filters and image dedupe,
        no JEV, no discipline classifier, no borrowing) for the tutor's planner to choose from.

        Returns ``{"choice", "labels", "route"}`` or ``{"error_type", ...}``.
        """
        candidates_mode = mode == CANDIDATES_MODE
        config = self._configure()
        judge = self._judge_client(config)
        kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
        status = None
        if kb_dir.is_dir() and has_library_identity(kb_dir):
            status = (await asyncio.to_thread(read_library_statuses, [kb_dir]))[kb_dir]
        if status is None or not status["usable"]:
            return {"error_type": "fts_index_missing", "needs_reindex": True}
        if not candidates_mode and not getattr(judge, "is_configured", lambda: True)():
            return {"error_type": "judge_not_configured", "needs_reindex": False}
        storage_dir = kb_dir
        try:
            chunks = await asyncio.to_thread(ChunkRefReader.read, storage_dir, list(ref_chunk_ids))
        except storage.FtsSchemaMismatch:
            return {"error_type": "fts_schema_mismatch", "needs_reindex": True}
        except (storage.FtsStorageError, sqlite3.Error, OSError):
            return {"error_type": "fts_query_failed", "needs_reindex": False}
        if not any(chunks):
            return {"error_type": "unknown_chunk_id", "unknown_chunk_ids": [str(ref_chunk_ids[0])]}
        # Unknown refs (window ids, passages of other libraries) are dropped and reported;
        # the first known one is the anchor.
        unresolved = [str(ref) for ref, chunk in zip(ref_chunk_ids, chunks) if chunk is None]
        resolved = [chunk for chunk in chunks if chunk is not None]
        labels: list[str] = []
        route: str | None
        if discipline_route:
            route = str(discipline_route)
        elif candidates_mode:
            # No model call in candidates mode: the route-free weak filter applies.
            route = None
        else:
            labels = await self._step_discipline(config, kb_name, query)
            route = resolve_discipline_route(labels)
        anchor = resolved[0]
        anchor_key = str(anchor["document_key"])
        anchor_text = FigureCandidateBuilder._reference_text(anchor)
        pools: dict[str, list[dict[str, Any]]] = {}
        for chunk in resolved:
            pools.setdefault(str(chunk["document_key"]), []).append(chunk)
        anchor_set = await asyncio.to_thread(
            self._figure_candidate_set, storage_dir, pools.pop(anchor_key)
        )
        anchor_candidates = with_forced_from_universe(
            anchor_set,
            anchor_text=anchor_text,
            anchor_document_key=anchor_key,
        )
        if candidates_mode:
            choice = coarse_candidates(
                route=route,
                anchor_candidates=anchor_candidates,
                anchor_text=anchor_text,
                anchor_document_key=anchor_key,
                cap=cap,
            )
            return {
                "choice": choice,
                "labels": labels,
                "route": route or "unclassified",
                "judge_requests": 0,
                "unresolved_refs": unresolved,
            }

        async def borrow_pools() -> list[list[FigureCandidate]]:
            """Built only when medicine actually borrows."""
            values: list[list[FigureCandidate]] = []
            for document_sources in pools.values():
                borrowed = await asyncio.to_thread(
                    self._figure_candidate_set, storage_dir, document_sources
                )
                values.append(list(borrowed.candidates))
            return values

        ledger = JudgeLedger(
            judge,
            request_budget=self.STEP_FIGURE_REQUEST_BUDGET,
            judge_model=config.jev_model,
        )
        deadline = time.monotonic() + float(config.search_timeout_seconds)
        state = _FigureJudgeState()
        judge_query = "\n\n".join(
            part for part in (str(query).strip(), str(step_text or "").strip()) if part
        )
        jev_judge = self._figure_judge(
            ledger=ledger,
            config=config,
            query=judge_query,
            kb_name=kb_name,
            deadline=deadline,
            required=min(
                self.FIGURE_SELECTION_MIN_REMAINING_SECONDS,
                max(0.05, float(config.judge_timeout_seconds)),
            ),
            state=state,
        )

        async def step_judge(candidates: list[FigureCandidate]) -> list[float | None] | None:
            try:
                return await jev_judge(candidates)
            except _FigureDeadline:
                return None  # No JEV scores, the degraded fallback applies

        choice = await achoose_figures(
            route=route,
            anchor_candidates=anchor_candidates,
            anchor_text=anchor_text,
            anchor_document_key=anchor_key,
            judge=step_judge,
            threshold=config.figure_threshold,
            cap=cap,
            borrow_pools=borrow_pools if route == "medicine" and pools else (),
        )
        return {
            "choice": choice,
            "labels": labels,
            "route": route,
            "judge_requests": state.requests,
            "unresolved_refs": unresolved,
        }

    async def _search_inner(self, query: str, kb_name: str, **kwargs: Any) -> dict[str, Any]:
        from deeptutor.services.rag.pipelines.library_search.search import search_kb

        return await search_kb(self, query, kb_name, **kwargs)

    async def search_own_libraries(
        self, query: str, libraries: Mapping[str, Path], **kwargs: Any
    ) -> dict[str, Any]:
        """Search the student's own libraries without a textbook library."""
        from deeptutor.services.rag.pipelines.library_search.search import search_own_libraries

        async with asyncio.timeout(self._configure().search_timeout_seconds):
            return await search_own_libraries(self, query, libraries, **kwargs)

    @staticmethod
    def _parse_search_intent(value: Any) -> RetrievalIntent | None:
        if value is None or isinstance(value, RetrievalIntent):
            return value
        if isinstance(value, Mapping):
            return RetrievalIntent.from_mapping(value)
        raise IntentError("intent must be an object")

    async def search(self, query: str, kb_name: str, **kwargs: Any) -> dict[str, Any]:
        if not str(query or "").strip():
            try:
                fallback_config = self._configure()
                fallback_top_k = int(kwargs.get("top_k") or fallback_config.top_k)
                fallback_top_k = max(1, min(fallback_top_k, 20))
            except Exception:
                fallback_top_k = None
            try:
                intent = self._parse_search_intent(kwargs.get("intent"))
            except IntentError:
                coverage = await asyncio.to_thread(
                    audit_kb_coverage,
                    resolve_kb_dir(self.kb_base_dir, kb_name),
                )
                return _error_result(
                    str(query),
                    error_type="bad_intent",
                    message="library_search retrieval intent is invalid.",
                    coverage=coverage,
                    needs_reindex=False,
                    requested_top_k=fallback_top_k,
                    warnings=["bad_intent"],
                )
            return _empty_result(
                str(query or ""),
                requested_top_k=fallback_top_k,
                intent=intent,
            )
        document_keys = kwargs.get("document_keys")
        if document_keys is not None:
            document_keys = [str(value) for value in document_keys]
        try:
            config = self._configure()
        except Exception:
            fallback_config = LibrarySearchConfig()
            try:
                fallback_top_k = int(kwargs.get("top_k") or fallback_config.top_k)
            except (TypeError, ValueError):
                fallback_top_k = fallback_config.top_k
            fallback_top_k = max(1, min(fallback_top_k, 20))
            coverage = await asyncio.to_thread(
                audit_kb_coverage, resolve_kb_dir(self.kb_base_dir, kb_name)
            )
            return _error_result(
                str(query),
                error_type="configuration_unavailable",
                message="library_search configuration is invalid.",
                coverage=coverage,
                needs_reindex=False,
                requested_top_k=fallback_top_k,
                retrieval={
                    "rounds": 0,
                    "queries": [],
                    "query_generation": "fallback",
                    "candidate_count": 0,
                    "returned_count": 0,
                    "qgate": {
                        "status": "unavailable",
                        "max_score": None,
                        "threshold": fallback_config.qgate_threshold,
                    },
                    "calibration": "unavailable",
                    "coverage": _coverage_summary(coverage),
                    "degraded": True,
                    "warnings": ["configuration_unavailable"],
                },
            )
        try:
            top_k = int(kwargs.get("top_k") or config.top_k)
        except (TypeError, ValueError):
            top_k = config.top_k
        top_k = max(1, min(top_k, 20))
        try:
            intent = self._parse_search_intent(kwargs.get("intent"))
        except IntentError:
            coverage = await asyncio.to_thread(
                audit_kb_coverage,
                resolve_kb_dir(self.kb_base_dir, kb_name),
            )
            return _error_result(
                str(query),
                error_type="bad_intent",
                message="library_search retrieval intent is invalid.",
                coverage=coverage,
                needs_reindex=False,
                requested_top_k=top_k,
                warnings=["bad_intent"],
            )
        if document_keys is not None and not document_keys:
            return _empty_result(
                str(query),
                requested_top_k=top_k,
                intent=intent,
            )
        try:
            async with asyncio.timeout(config.search_timeout_seconds):
                return await self._search_inner(
                    str(query),
                    kb_name,
                    top_k=top_k,
                    document_keys=document_keys,
                    intent=intent,
                    exclude_chunk_ids=[str(v) for v in kwargs.get("exclude_chunk_ids") or ()],
                    exclude_asset_ids=[str(v) for v in kwargs.get("exclude_asset_ids") or ()],
                    row_scope=kwargs.get("row_scope")
                    if isinstance(kwargs.get("row_scope"), RowScope)
                    else None,
                    citation_numberer=kwargs.get("citation_numberer"),
                    learner_hint=kwargs.get("learner_hint")
                    if isinstance(kwargs.get("learner_hint"), Mapping)
                    else None,
                    discipline=kwargs.get("discipline")
                    if isinstance(kwargs.get("discipline"), Mapping)
                    else None,
                    **{
                        key: kwargs[key]
                        for key in ("own_libraries", "held_hashes")
                        if kwargs.get(key)
                    },
                )
        except (storage.FtsStorageError, sqlite3.Error) as exc:
            index_failure = isinstance(exc, storage.FtsStorageError) or getattr(
                exc, "sqlite_errorcode", None
            ) in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_SCHEMA}
            coverage = await asyncio.to_thread(
                audit_kb_coverage, resolve_kb_dir(self.kb_base_dir, kb_name)
            )
            return _error_result(
                str(query),
                error_type="fts_schema_mismatch"
                if isinstance(exc, storage.FtsSchemaMismatch)
                else "fts_index_missing"
                if index_failure
                else "fts_query_failed",
                message="Knowledge base FTS index needs rebuilding.",
                coverage=coverage,
                needs_reindex=index_failure,
                requested_top_k=top_k,
                intent=intent,
            )
        except TimeoutError:
            kb_dir = resolve_kb_dir(self.kb_base_dir, kb_name)
            coverage = await asyncio.to_thread(audit_kb_coverage, kb_dir)
            return _error_result(
                str(query),
                error_type="search_timeout",
                message=f"Knowledge base '{kb_name}' search exceeded its time budget.",
                coverage=coverage,
                needs_reindex=False,
                requested_top_k=top_k,
                intent=intent,
                retrieval={
                    "rounds": 0,
                    "queries": [],
                    "query_generation": "fallback",
                    "candidate_count": 0,
                    "returned_count": 0,
                    "qgate": {
                        "status": "unavailable",
                        "max_score": None,
                        "threshold": config.qgate_threshold,
                    },
                    "calibration": "unavailable",
                    "coverage": _coverage_summary(coverage),
                    "degraded": True,
                    "warnings": ["search_timeout"],
                },
            )


async def build_default_pipeline(kb_base_dir: str | None = None) -> LibrarySearchPipeline:
    return LibrarySearchPipeline(kb_base_dir)


__all__ = ["LibrarySearchPipeline", "PROVIDER", "build_default_pipeline"]
