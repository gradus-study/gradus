"""KB retrieval orchestration; only figure selection asks JEV."""

import asyncio
from collections.abc import Callable, Collection, Mapping
import logging
from pathlib import Path
import re
import time
from typing import Any

from deeptutor.knowledge.document_registry import (
    document_registry,
    ensure_library_label,
)
from deeptutor.services.rag.doc_weights import doc_multipliers
from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.library_search_client import (
    LibrarySearchServiceError,
    project_passage,
    rerank_rows,
)
from deeptutor.services.rag.library_search_client import from_env as library_search_client
from deeptutor.services.rag.library_search_readers import (
    has_library_identity,
    read_library_statuses,
)
from deeptutor.services.rag.pipelines.library_search.coverage import (
    audit_kb_coverage,
    can_search,
    indexed_and_unread_documents,
)
from deeptutor.services.rag.pipelines.library_search.discipline_filter import DisciplineFtsExecutor
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    GivenDiscipline,
    ScopeBoard,
)
from deeptutor.services.rag.pipelines.library_search.figures import (
    DISCIPLINE_FIGURE_ROUTES,
    resolve_discipline_route,
)
from deeptutor.services.rag.pipelines.library_search.final_sources import (
    content_hash,
    dedup_by_content,
)
from deeptutor.services.rag.pipelines.library_search.lanes import (
    BookLanguageQueries,
    BookLanguageQueryWriter,
    FtsQueryExecutor,
    JudgeLedger,
    LanguageLane,
    SourceLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.language import (
    QueryText,
    SpanKind,
    SpanSplitter,
)
from deeptutor.services.rag.pipelines.library_search.position import parse_position
from deeptutor.services.rag.pipelines.library_search.query_expander import NEED_MORE_INTENTS

from .config import HybridConfig
from .other_language import in_chinese
from .own_libraries import OwnLibraries
from .recall import book_languages, concept_plan, locator_hits, matched_concepts, plan_hits

logger = logging.getLogger(__name__)

#: One rerank request reads this many passages.
RERANK_POOL = 50
#: Looking up the text of the passages the caller holds may wait this long for the id index.
HELD_TEXT_SECONDS = 3.0
_LIBRARY_PASSAGE = re.compile(r"[0-9a-f]{64}")


async def _held_contents(
    held_ids: set[str],
    library_ids: Collection[str] = (),
) -> set[str] | None:
    """Content hashes of the passages the caller holds, so that no copy of them comes back.

    ``None`` if they could not be read; the held ids themselves are left out even then.
    """
    # Web pages and what the student sent have ids of another form and are not in this index.
    chunk_ids = sorted(value for value in held_ids if _LIBRARY_PASSAGE.fullmatch(value))
    if not chunk_ids:
        return set()
    targets: list[str | None] = list(dict.fromkeys(library_ids)) or [None]
    found: set[str] = set()
    remaining = list(chunk_ids[:200])
    try:
        async with asyncio.timeout(HELD_TEXT_SECONDS):
            from deeptutor.services.rag.library_search_client import from_env

            client = from_env(timeout=HELD_TEXT_SECONDS)
            for label in targets:
                if not remaining:
                    break
                payload: dict[str, Any] = {
                    "schema_version": "lib.read.v1",
                    "kind": "passages",
                    "chunk_ids": remaining,
                    "limit": min(500, len(remaining)),
                }
                if label is not None:
                    payload["library_id"] = label
                try:
                    response = await client.read(payload)
                except LibrarySearchServiceError as exc:
                    if label is None or not str(exc).startswith("read_http_404_"):
                        raise
                    if len(remaining) == 1:
                        continue
                    next_remaining: list[str] = []
                    for chunk_id in remaining:
                        try:
                            single = await client.read(
                                {
                                    "schema_version": "lib.read.v1",
                                    "kind": "passages",
                                    "chunk_ids": [chunk_id],
                                    "limit": 1,
                                    "library_id": label,
                                }
                            )
                        except LibrarySearchServiceError as single_exc:
                            if not str(single_exc).startswith("read_http_404_"):
                                raise
                            next_remaining.append(chunk_id)
                            continue
                        found.update(
                            content_hash(row["passage"]["text"])
                            for row in single["passages"]
                            if row["passage"]["text"].strip()
                        )
                    remaining = next_remaining
                    continue
                found_ids = {row["passage"]["chunk_id"] for row in response["passages"]}
                found.update(
                    content_hash(row["passage"]["text"])
                    for row in response["passages"]
                    if row["passage"]["text"].strip()
                )
                remaining = [chunk_id for chunk_id in remaining if chunk_id not in found_ids]
    except Exception as exc:  # Leaving out copies is optional; the search goes on.
        logger.warning("held_passages_unread type=%s", type(exc).__name__)
        return None
    return found


async def _all_held_contents(
    held_ids: set[str], directories: Collection[Path]
) -> tuple[frozenset[str], bool]:
    """Content hashes of service-owned passages and whether the read failed."""
    if not directories:
        return frozenset(), False
    labels: list[str] = []
    for folder in directories:
        metadata_file = Path(folder) / "metadata.json"
        if metadata_file.is_file():
            try:
                labels.append(ensure_library_label(metadata_file))
            except Exception:
                continue
    found = await _held_contents(held_ids, labels)
    return frozenset(found or ()), found is None


async def library_passage_hashes(
    folders: Collection[Path], chunk_ids: Collection[str]
) -> tuple[frozenset[str], bool]:
    """Content hashes of these passages in the libraries, and whether one could not be read."""
    if not folders or not any(_LIBRARY_PASSAGE.fullmatch(value) for value in chunk_ids):
        return frozenset(), False
    if not any(folder.is_dir() and has_library_identity(folder) for folder in folders):
        return frozenset(), False
    return await _all_held_contents(set(chunk_ids), folders)


def _held_test(
    held_ids: set[str], held_hashes: Collection[str]
) -> Callable[[dict[str, Any]], bool]:
    """Whether a passage of any searched library is one the caller holds, or a copy of it."""

    def is_held(row: dict[str, Any]) -> bool:
        return bool(held_ids) and (
            str(row.get("chunk_id") or "") in held_ids
            or content_hash(row.get("content")) in held_hashes
        )

    return is_held


async def rank_passages(
    query: str,
    rows: list[dict[str, Any]],
    *,
    timeout: float,
    stop: asyncio.Future[Any] | None = None,
) -> tuple[list[dict[str, Any]], list[Exception]]:
    """Score passages by their ``text``, best first, and return the failures of the requests.

    Each request takes ``RERANK_POOL`` passages, and all share one time limit, which ``stop`` may
    end earlier. They are sent one at a time: all students share the few places of the client.
    The model judges every passage alone, so scores of different requests compare. Passages
    without an answer follow the scored ones, unscored and in the order given.
    """
    scoring = asyncio.create_task(rerank_rows(rows, query, timeout=timeout))
    if stop is not None:
        done, _ = await asyncio.wait({scoring, stop}, return_when="FIRST_COMPLETED")
        if scoring not in done:
            scoring.cancel()
            ranked = [dict(row, score=None) for row in rows]
            failures = [TimeoutError()]
        else:
            ranked, failures = scoring.result()
    else:
        ranked, failures = await scoring
    return ranked, failures


def _query_languages(question: QueryText, config: Any, warnings: list[str]) -> list[str]:
    primary = question.primary_language
    if primary == "neutral":
        warnings.append("neutral_only")
        return ["en"]
    others = [language for language in ("zh", "en") if language != primary]
    return [primary, *(others if config.max_queries > 1 else [])]


def _lanes(
    languages: list[str],
    writers: dict[str, Any],
    question: QueryText,
    config: Any,
    *,
    intent: Any,
    scope_board: Any = None,
) -> list[LanguageLane]:
    return [
        LanguageLane(
            language,
            writers.get(language, SourceLaneQueryWriter(language)),
            question,
            per_round_limit=max(1, config.max_queries // len(languages)),
            intent=intent,
            scope_board=scope_board,
        )
        for language in languages
    ]


async def _run_queries(lanes: list[LanguageLane], executor: Any, deadline: float) -> None:
    """Write and run the queries of one round, with the language checks but without a judge."""
    tasks = [
        asyncio.create_task(lane.generate_round(1, executor, None, deadline)) for lane in lanes
    ]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


def _translated(question: QueryText, queries: Collection[str]) -> bool:
    """Whether a query adds words of the language that the question is not in.

    A writer may answer in the question's language; what the language check leaves of that are
    the question's own symbols and units, which find nothing in the other language.
    """
    kind = SpanKind.EN if in_chinese(question.text) else SpanKind.HAN
    known = {span.text.casefold() for span in question.spans if span.kind is kind}
    splitter = SpanSplitter()
    return any(
        span.kind is kind and span.text.casefold() not in known
        for query in queries
        for span in splitter.split(query)
    )


def _query_generation(lanes: list[LanguageLane]) -> str:
    written = any("llm" in entry.get("sources", []) for lane in lanes for entry in lane.state.trace)
    return "llm" if written else "fallback"


async def search_own_libraries(
    pipeline: Any,
    query: str,
    own_libraries: Mapping[str, Path],
    *,
    intent: Any,
    exclude_chunk_ids: Any = (),
    held_hashes: Collection[str] = (),
    timeout: float | None = None,
    textbook: asyncio.Future[Any] | None = None,
) -> dict[str, Any]:
    """Search only the student's own libraries, without the textbook library.

    The queries are written as for the textbook, so an English file is found by a Chinese question.
    ``held_hashes`` are the texts of ``exclude_chunk_ids``, wherever they came from. When
    ``timeout`` ends, passages that were found but not yet scored are returned without a score.
    """
    config = pipeline._configure()
    started = time.monotonic()
    seconds = config.search_timeout_seconds
    seconds = seconds if timeout is None else max(0.0, min(seconds, timeout))
    deadline = started + seconds
    own = await OwnLibraries.open(own_libraries)
    retrieval: dict[str, Any] = {"queries": []}
    if own.directories:
        excluded = {str(value) for value in exclude_chunk_ids or ()}
        question = QueryText(query)
        writers, warnings = pipeline._lane_writer_map(config)
        # The lanes only write and check the queries here; the own libraries run them all at once.
        executor = FtsQueryExecutor(
            lambda *_args, **_kwargs: [], storage_dir=None, per_query_limit=1, document_keys=None
        )
        lanes = _lanes(
            _query_languages(question, config, warnings), writers, question, config, intent=intent
        )
        # A slow writer must leave time to find something, with the question's own words.
        writing = started + seconds / 2
        try:
            async with asyncio.timeout(writing - time.monotonic()):
                await _run_queries(lanes, executor, writing)
        except TimeoutError:
            logger.warning("own_library_queries_unwritten")
        queries = list(dict.fromkeys(executor.executed_queries)) or [query]
        retrieval.update(
            queries=queries,
            query_generation=_query_generation(lanes),
        )
        found = await own.search(
            pipeline,
            query,
            queries,
            is_held=_held_test(excluded, held_hashes),
            translated=_translated(question, queries),
            timeout=max(0, deadline - time.monotonic()),
            textbook=textbook,
            exclude_chunk_ids=tuple(excluded),
            exclude_content_hashes=tuple(held_hashes),
        )
    else:
        found = await own.search(
            pipeline, query, [], is_held=lambda row: False, translated=True, timeout=0
        )
    return {"sources": [], "figures": [], "own": found, "retrieval": retrieval}


async def search_kb(
    pipeline: Any,
    query: str,
    kb_name: str,
    *,
    top_k: int,
    document_keys: list[str] | None,
    intent: Any,
    exclude_chunk_ids: Any = (),
    exclude_asset_ids: Any = (),
    row_scope: Any = None,
    citation_numberer: Any = None,
    learner_hint: Any = None,
    discipline: Any = None,
    own_libraries: Mapping[str, Path] | None = None,
    held_hashes: Collection[str] = (),
) -> dict[str, Any]:
    """``own_libraries`` maps references of the student's own libraries to their folders.

    What they hold is returned apart under ``own``; ``sources`` are this library's.
    ``held_hashes`` are the texts of those ``exclude_chunk_ids`` that lie in no searched library.
    """
    return await _search_kb_service(
        pipeline,
        query,
        kb_name,
        top_k=top_k,
        document_keys=document_keys,
        intent=intent,
        exclude_chunk_ids=exclude_chunk_ids,
        exclude_asset_ids=exclude_asset_ids,
        citation_numberer=citation_numberer,
        row_scope=row_scope,
        learner_hint=learner_hint,
        discipline=discipline,
        own_libraries=own_libraries,
        held_hashes=held_hashes,
    )


async def _search_kb_service(
    pipeline: Any,
    query: str,
    kb_name: str,
    *,
    top_k: int,
    document_keys: list[str] | None,
    intent: Any,
    exclude_chunk_ids: Any,
    exclude_asset_ids: Any,
    citation_numberer: Any,
    row_scope: Any,
    learner_hint: Any,
    discipline: Any,
    own_libraries: Mapping[str, Path] | None,
    held_hashes: Collection[str],
) -> dict[str, Any]:
    from deeptutor.services.rag.pipelines.library_search.pipeline import (
        _COVERAGE_ERRORS,
        _coverage_summary,
        _error_result,
    )

    config = pipeline._configure()
    deadline = time.monotonic() + config.search_timeout_seconds
    kb_dir = resolve_kb_dir(pipeline.kb_base_dir, kb_name)
    status = None
    if kb_dir.is_dir() and has_library_identity(kb_dir):
        status = (await asyncio.to_thread(read_library_statuses, [kb_dir]))[kb_dir]
    if status is None or not status["usable"]:
        coverage = await asyncio.to_thread(
            audit_kb_coverage,
            kb_dir,
            prepared_document_keys=[],
        )
        coverage["status"] = "missing_index"
        if status is not None:
            coverage["detail"] = (
                f"Service reports no usable full-text index: {status['reason_code']}."
            )
        return _error_result(
            query,
            error_type="fts_index_missing",
            message="Knowledge base FTS index needs rebuilding.",
            coverage=coverage,
            needs_reindex=True,
            requested_top_k=top_k,
            intent=intent,
        )
    directory = kb_dir
    metadata_file = kb_dir / "metadata.json"
    entries = document_registry(metadata_file)
    id_by_path = {str(entry["path"]): document_id for document_id, entry in entries.items()}
    to_id = id_by_path.__getitem__
    coverage = await asyncio.to_thread(audit_kb_coverage, kb_dir, storage_dir=kb_dir)
    if not can_search(coverage):
        return _error_result(
            query,
            error_type=_COVERAGE_ERRORS.get(str(coverage.get("status")), "fts_index_missing"),
            message="Knowledge base FTS index needs rebuilding.",
            coverage=coverage,
            needs_reindex=True,
            requested_top_k=top_k,
            intent=intent,
        )
    excluded = {str(value) for value in exclude_chunk_ids or ()}
    own = await OwnLibraries.open(own_libraries or {})
    held_here, held_unread = await _all_held_contents(excluded, [directory, *own.directories])
    is_held = _held_test(excluded, held_here | set(held_hashes))
    held_hits: set[str] = set()
    searched_keys = document_keys
    if coverage.get("stale_document_count"):
        # A deleted file is still in the index.
        present, _, _ = await asyncio.to_thread(indexed_and_unread_documents, kb_dir)
        searched_keys = [key for key in present if document_keys is None or key in document_keys]
    documents = set(searched_keys) if searched_keys is not None else None

    def keep(row: dict[str, Any]) -> bool:
        if (documents is not None and row.get("document_key") not in documents) or (
            row_scope is not None and row_scope.blocks(row)
        ):
            return False
        if is_held(row):
            held_hits.add(str(row.get("chunk_id") or ""))
            return False
        return True

    question = QueryText(query)
    writers, warnings = pipeline._lane_writer_map(config)
    given = GivenDiscipline.of(discipline)
    catalog, discipline_status = pipeline._scope_setup(config, kb_name, document_keys, given)
    weights = doc_multipliers(kb_dir, kb_base_dir=Path(pipeline.kb_base_dir), kb_name=kb_name)

    # Query writing and discipline policy remain here; the service owns recall and ranking.
    def runner(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

    executor_kwargs = {
        "storage_dir": directory,
        "per_query_limit": 100,
        "document_keys": searched_keys,
        "row_filter": lambda rows: [row for row in rows if keep(row)],
    }
    board = None
    if catalog is not None:
        executor = DisciplineFtsExecutor(
            runner,
            **executor_kwargs,
            catalog=catalog,
            backfill_min=config.discipline_backfill_min or 100,
        )
        board = ScopeBoard(
            catalog,
            learner_hint,
            on_scope=executor.apply_scope,
            given=given if given.decided else None,
        )
    else:
        executor = FtsQueryExecutor(runner, **executor_kwargs)
    languages = _query_languages(question, config, warnings)
    service_document_keys = (
        [to_id(key) for key in document_keys] if document_keys is not None else None
    )
    planned, book_langs = await asyncio.gather(
        concept_plan(pipeline, query, intent, config, writers),
        book_languages(pipeline, directory, service_document_keys),
    )
    if parse_position(query) is not None or planned.status in pipeline.CONCEPT_ACTIVE_STATUSES:
        for language in book_langs:
            if language not in languages:
                languages.append(language)
            writers[language] = BookLanguageQueryWriter(
                writers.get(language, SourceLaneQueryWriter(language)),
                BookLanguageQueries.build(question, language, intent),
            )
    lanes = _lanes(languages, writers, question, config, intent=intent, scope_board=board)
    if board is not None:
        board.begin_round(1, languages)
    try:
        await _run_queries(lanes, executor, deadline)
        need_more = intent is not None and intent.intent_id in NEED_MORE_INTENTS
        if planned.concepts or need_more:
            planned = planned.with_lane_queries(executor.executed_queries)
            await plan_hits(planned, executor)
        scope_keys = executor.scope_keys if isinstance(executor, DisciplineFtsExecutor) else None
        locator_keys = scope_keys if scope_keys is not None else searched_keys
        located, figure_locator, position_trace = await locator_hits(
            pipeline,
            directory,
            query,
            [to_id(key) for key in locator_keys] if locator_keys is not None else None,
        )
        for row in located:
            row["document_key"] = str(entries[row["document_key"]]["path"])
    except BaseException:
        raise
    lane_queries = [
        entry["query"]
        for lane in lanes
        for entry in lane.state.trace
        if entry.get("status") == "executed"
    ]
    query_order = list(dict.fromkeys([*lane_queries, *executor.executed_queries]))
    library_id = ensure_library_label(metadata_file)
    keyword_queries = [
        {
            "query": text,
            "lane": f"query-{index}",
            "recall_count": 100,
            "document_keys": (
                [to_id(key) for key in (scope_keys if scope_keys is not None else searched_keys)]
                if scope_keys is not None or searched_keys is not None
                else None
            ),
            "document_weights": {to_id(key): value for key, value in weights.items()},
        }
        for index, text in enumerate(query_order)
    ]
    if not keyword_queries:
        keyword_queries = [
            {
                "query": query,
                "lane": "fallback",
                "recall_count": 100,
                "document_keys": (
                    [
                        to_id(key)
                        for key in (scope_keys if scope_keys is not None else searched_keys)
                    ]
                    if scope_keys is not None or searched_keys is not None
                    else None
                ),
                "document_weights": {to_id(key): value for key, value in weights.items()},
            }
        ]
    secondary = (
        list(executor.catalog.secondary_keys_for(executor.scope))
        if isinstance(executor, DisciplineFtsExecutor) and executor.scope is not None
        else []
    )
    backfill = None
    if scope_keys:
        backfill = {
            "minimum_candidates": config.discipline_backfill_min or 100,
            "queries": [{**item, "document_keys": None} for item in keyword_queries],
        }
    payload = {
        "schema_version": "lib.search.v2",
        "library_ids": [library_id],
        "plan": {
            "question": query,
            "keyword_queries": keyword_queries,
            "vector_mode": "eligible_documents",
            "reserved_chunk_ids": [
                str(row["chunk_id"]) for row in located if keep(row) and row.get("chunk_id")
            ],
            "in_scope_document_keys": (
                [to_id(key) for key in scope_keys] if scope_keys is not None else None
            ),
            "backfill": backfill,
            "secondary_document_keys": [to_id(key) for key in secondary],
            "secondary_weight": config.secondary_label_weight,
            "candidate_cap": 50,
        },
        **(
            {"document_keys": [to_id(key) for key in searched_keys]}
            if searched_keys is not None
            else {}
        ),
        "exclude_chunk_ids": list(excluded),
        "exclude_document_keys": [to_id(key) for key in row_scope.exclude_documents]
        if row_scope
        else [],
        "required_document_keys": [to_id(key) for key in row_scope.documents]
        if row_scope and row_scope.documents
        else None,
        "page_document_key": (
            to_id(row_scope.page_bounds.document_key)
            if row_scope and row_scope.page_bounds and row_scope.page_bounds.document_key != "any"
            else None
        ),
        "page_index_start": row_scope.page_bounds.start
        if row_scope and row_scope.page_bounds
        else None,
        "page_index_end": row_scope.page_bounds.end
        if row_scope and row_scope.page_bounds
        else None,
        "exclude_pages": {
            to_id(key): [
                {"page_index_start": start, "page_index_end": end} for start, end in ranges
            ]
            for key, ranges in (row_scope.exclude_pages.items() if row_scope else [])
        },
        "exclude_content_hashes": list(held_here | set(held_hashes)),
        "limit": max(top_k, 1),
    }
    textbook_done = asyncio.get_running_loop().create_future() if own_libraries else None
    own_task = (
        asyncio.create_task(
            search_own_libraries(
                pipeline,
                query,
                own_libraries,
                intent=intent,
                exclude_chunk_ids=exclude_chunk_ids,
                held_hashes=held_here | set(held_hashes),
                timeout=max(0.0, deadline - time.monotonic()),
                textbook=textbook_done,
            )
        )
        if own_libraries
        else None
    )
    try:
        response = await library_search_client().search(payload)
    except LibrarySearchServiceError:
        if textbook_done is not None and not textbook_done.done():
            textbook_done.set_result(None)
        if own_task is not None:
            own_task.cancel()
            await asyncio.gather(own_task, return_exceptions=True)
        return _error_result(
            query,
            error_type="library_search_service_failed",
            message="Library search service could not complete the search.",
            coverage=coverage,
            needs_reindex=False,
            requested_top_k=top_k,
            intent=intent,
        )
    finally:
        if textbook_done is not None and not textbook_done.done():
            textbook_done.set_result(None)
    local_keys = searched_keys
    if local_keys is None:
        local_keys, _, _ = await asyncio.to_thread(indexed_and_unread_documents, kb_dir)
    backend_keys = {document_id: entry["path"] for document_id, entry in entries.items()}
    ranked = []
    for value in response["results"]:
        row = project_passage(value, library_ref=kb_name)
        service_key = row["document_key"]
        if service_key not in backend_keys:
            raise LibrarySearchServiceError("Unknown document key in search response")
        row["document_id"] = service_key
        row["document_key"] = backend_keys[service_key]
        ranked.append(row)
    own_result = None
    degradations = response.get("degradations") or []
    # Only a failed rerank leaves the passages without a trustworthy match score.
    failure = (
        "dependency_unavailable"
        if any(item["stage"] == "rerank" for item in degradations)
        else None
    )
    vector_degradations = list(
        dict.fromkeys(item["reason_code"] for item in degradations if item["stage"] == "vector")
    )
    if own_task is not None:
        own_result = (await own_task).get("own")
    for row in ranked:
        row["_concepts"] = matched_concepts(planned, row)
    selected = dedup_by_content(ranked)[:top_k]
    concept_coverage = pipeline._public_concept_coverage(planned, {}, ranked, selected)
    try:
        await asyncio.to_thread(pipeline._attach_section_headers, directory, selected)
    except Exception as exc:
        logger.warning(
            "optional_section_headers_unavailable paths=%s type=%s",
            sorted({str(row.get("document_key") or "") for row in selected}),
            type(exc).__name__,
        )
        warnings.append("optional_metadata_unavailable")
    sources = [pipeline._source(row) for row in selected]
    scores = [row["score"] for row in selected if row.get("score") is not None]
    best = max(scores, default=None)
    degraded = best is None or best < HybridConfig.from_env().web_threshold
    figure_ledger = None
    figure_route = DISCIPLINE_FIGURE_ROUTES.get(given.main) if given.decided else None
    if figure_route is None and isinstance(executor, DisciplineFtsExecutor):
        labels = executor.scope_labels()
        figure_route = resolve_discipline_route(labels) if labels else None
    try:
        figure_ledger = JudgeLedger(
            pipeline._judge_client(config),
            request_budget=config.qgate_max_calls,
            intent=intent,
        )
        if given.decided and figure_route == "other":
            figures = pipeline._skipped_figures_result(reason="discipline_other")
        else:
            # Finish optional selection before the outer search deadline cancels completed text.
            figure_deadline = deadline - min(1, config.search_timeout_seconds * 0.1)
            async with asyncio.timeout(max(0, figure_deadline - time.monotonic())):
                figures = await pipeline._retrieve_figures(
                    query=query,
                    storage_dir=directory,
                    sources=[pipeline._source(row) for row in ranked[: pipeline.FIGURE_POOL_SIZE]],
                    ledger=figure_ledger,
                    config=config,
                    deadline=figure_deadline,
                    kb_name=kb_name,
                    discipline_route=figure_route,
                    exclude_asset_ids=exclude_asset_ids,
                )
    except Exception:
        figures = pipeline._skipped_figures_result(reason="figure_unavailable")
        figures["warnings"] = [*figures["warnings"], "figure_unavailable"]
    content = pipeline._content_from_sources(sources, next_number=citation_numberer)
    if board is not None:
        record = board.record(1)
        record.queries_n = len(executor.executed_queries)
        record.n_in_scope = sum(not row.get("backfill") for row in ranked)
        record.n_backfill = sum(bool(row.get("backfill")) for row in ranked)
        secondary_keys = (
            set(executor.catalog.secondary_keys_for(executor.scope))
            if isinstance(executor, DisciplineFtsExecutor) and executor.scope is not None
            else set()
        )
        record.n_secondary = sum(row.get("document_key") in secondary_keys for row in ranked)
    return {
        "query": query,
        "provider": "library_search",
        "answer": content,
        "content": content,
        "sources": sources,
        **({"own": own_result} if own_libraries else {}),
        "figures": figures["figures"],
        "figure_candidates_count": figures["figure_candidates_count"],
        "retrieval": {
            **({"hybrid_failure": failure} if failure else {}),
            "requested_top_k": top_k,
            **({"intent": intent.to_public()} if intent else {}),
            "rounds": 1,
            "queries": list(dict.fromkeys(executor.executed_queries)),
            "query_generation": _query_generation(lanes),
            "concept_plan": planned.to_public(),
            "concept_usage": planned.usage_public(),
            **({"concept_coverage": concept_coverage} if concept_coverage is not None else {}),
            "omitted_languages": [
                language for language in ("zh", "en") if language not in languages
            ],
            "missing_languages": [lane.language for lane in lanes if not lane.state.trace],
            "query_warnings": [
                *warnings,
                *(warning for lane in lanes for warning in lane.state.warnings),
            ],
            "lanes": [
                {
                    "language": lane.language,
                    "queries": lane.state.trace,
                    "warnings": list(lane.state.warnings),
                    "gate": {"status": "not_evaluated" if lane.state.trace else "no_query"},
                }
                for lane in lanes
            ],
            "candidate_count": len(ranked),
            "held_passages": len(held_hits),
            "held_text_unread": held_unread,
            "returned_count": len(sources),
            "qgate": {
                "status": "failed" if degraded else "passed",
                "max_score": best,
                "threshold": HybridConfig.from_env().web_threshold,
            },
            "calibration": "library_search_service",
            "degraded": degraded,
            "warnings": [
                *warnings,
                *(warning for lane in lanes for warning in lane.state.warnings),
                *([failure] if failure else []),
                *vector_degradations,
                *figures["warnings"],
            ],
            "coverage": _coverage_summary(coverage),
            "judge_calls": figure_ledger.requests_used if figure_ledger else 0,
            "judge_requests": figure_ledger.requests_used if figure_ledger else 0,
            "jev_usage": {
                "input_tokens": figure_ledger.input_tokens if figure_ledger else 0,
                "cost": figure_ledger.cost if figure_ledger else None,
            },
            "figure_selection": figures["figure_selection"],
            "discipline_filter": {
                "status": discipline_status,
                "backfill": executor.backfill_status
                if isinstance(executor, DisciplineFtsExecutor)
                else "none",
            },
            **({"discipline_rounds": board.to_trace()} if board else {}),
            **(
                {"trace": {"figure_locator": figure_locator, "position": position_trace}}
                if config.trace_enabled
                else {}
            ),
        },
    }
