"""KB retrieval orchestration; only figure selection asks JEV."""

import asyncio
from collections.abc import Awaitable, Callable, Collection, Mapping
from functools import partial
import logging
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

from deeptutor.services.rag.doc_weights import doc_multipliers
from deeptutor.services.rag.index_probe import (
    latest_published_fulltext_index_version,
    latest_ready_provider_version,
)
from deeptutor.services.rag.kb_paths import resolve_kb_dir
from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity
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
from deeptutor.services.rag.pipelines.library_search.figure_refs import ChunkRefReader
from deeptutor.services.rag.pipelines.library_search.figures import (
    DISCIPLINE_FIGURE_ROUTES,
    resolve_discipline_route,
)
from deeptutor.services.rag.pipelines.library_search.final_sources import (
    content_hash,
    dedup_by_content,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.storage import FtsStorageError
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

from .client import HybridUnavailable, shared_client
from .config import HybridConfig
from .index import load_index
from .other_language import in_chinese
from .own_libraries import OwnLibraries
from .ranking import reciprocal_rank_fusion
from .recall import book_languages, concept_plan, locator_hits, matched_concepts, plan_hits

logger = logging.getLogger(__name__)

#: One rerank request reads this many passages.
RERANK_POOL = 50
#: A rerank request that others wait for may take this long, with its wait for a place. It takes
#: 0.6 s for short passages and 0.8 s for long ones (measured).
REQUEST_SECONDS = 3.0
#: Looking up the text of the passages the caller holds may wait this long for the id index.
HELD_TEXT_SECONDS = 3.0
_LIBRARY_PASSAGE = re.compile(r"[0-9a-f]{32}")


async def _held_contents(
    directory: Path, held_ids: set[str], *, remember: bool = True
) -> set[str] | None:
    """Content hashes of the passages the caller holds, so that no copy of them comes back.

    ``None`` if they could not be read; the held ids themselves are left out even then.
    """
    # Web pages and what the student sent have ids of another form and are not in this index.
    chunk_ids = sorted(value for value in held_ids if _LIBRARY_PASSAGE.fullmatch(value))
    if not chunk_ids:
        return set()
    try:
        async with asyncio.timeout(HELD_TEXT_SECONDS):
            rows = await asyncio.to_thread(
                ChunkRefReader.read, directory, chunk_ids, remember=remember
            )
    except Exception as exc:  # Leaving out copies is optional; the search goes on.
        logger.warning("held_passages_unread type=%s", type(exc).__name__)
        return None
    return {content_hash(row["content"]) for row in rows if row and row["content"].strip()}


async def _all_held_contents(
    held_ids: set[str], directories: Collection[Path], *, remember: Path | None = None
) -> tuple[frozenset[str], bool]:
    """``_held_contents`` of all these indexes, and whether one of them could not be read."""
    found = await asyncio.gather(
        *(
            _held_contents(directory, held_ids, remember=directory == remember)
            for directory in directories
        )
    )
    hashes: set[str] = set().union(*(texts or () for texts in found))
    return frozenset(hashes), any(texts is None for texts in found)


def _index_directory(kb_dir: Path) -> Path | None:
    version = latest_ready_provider_version(
        kb_dir, "library_search"
    ) or latest_published_fulltext_index_version(kb_dir)
    return Path(str(version["storage_path"])) if version else None


async def library_passage_hashes(
    folders: Collection[Path], chunk_ids: Collection[str]
) -> tuple[frozenset[str], bool]:
    """Content hashes of these passages in the libraries, and whether one could not be read."""
    if not folders or not any(_LIBRARY_PASSAGE.fullmatch(value) for value in chunk_ids):
        return frozenset(), False
    async with asyncio.timeout(HELD_TEXT_SECONDS):
        directories = await asyncio.gather(
            *(asyncio.to_thread(_index_directory, folder) for folder in folders)
        )
    # A library without an index has given nothing.
    return await _all_held_contents(set(chunk_ids), [path for path in directories if path])


def _held_test(
    held_ids: set[str], held_hashes: Collection[str]
) -> Callable[[dict[str, Any]], bool]:
    """Whether a passage of any searched library is one the caller holds, or a copy of it."""

    def is_held(row: dict[str, Any]) -> bool:
        return bool(held_ids) and (
            ChunkIdentity.of(row)[0] in held_ids or content_hash(row.get("content")) in held_hashes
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
    now = asyncio.get_running_loop().time
    deadline = now() + timeout
    waiting = [rows[start : start + RERANK_POOL] for start in range(0, len(rows), RERANK_POOL)]
    ranked: list[dict[str, Any]] = []
    failures: list[Exception] = []

    async def score_all() -> None:
        while waiting and now() < deadline:
            batch = waiting[0]
            # The last request has nobody to leave time for.
            limit = deadline if len(waiting) == 1 else min(deadline, now() + REQUEST_SECONDS)
            try:
                async with asyncio.timeout_at(limit):
                    client = shared_client()
                    client.check_available()
                    scored = await client.rerank(
                        query, [dict(row, content=row["text"]) for row in batch]
                    )
            except Exception as exc:
                logger.warning("passage_rerank_unavailable type=%s", type(exc).__name__)
                failures.append(exc)
                ranked.extend(batch)
            else:
                ranked.extend({key: row[key] for key in row if key != "content"} for row in scored)
            waiting.pop(0)

    scoring = asyncio.create_task(score_all())
    try:
        await asyncio.wait({scoring, stop} if stop else {scoring}, return_when="FIRST_COMPLETED")
    finally:
        scoring.cancel()
    if waiting:
        failures.append(TimeoutError())
        ranked += [row for batch in waiting for row in batch]

    def order(row: dict[str, Any]) -> tuple[bool, float]:
        value = row.get("score")
        return value is None, -(value or 0.0)

    # The sort is stable, so unscored passages keep their order.
    return sorted(ranked, key=order), failures


async def recall_dense(
    query: str,
    directory: Path,
    keep: Any,
    *,
    document_keys: list[str] | None = None,
    row_scope: Any = None,
    client: Any = None,
) -> tuple[list[dict[str, Any]], Any]:
    """The passages nearest to the question in meaning, and the client that embedded it.

    It needs only the question and the filters, not the full-text hits. Loading the index can take
    many seconds when it is not in memory, because its check reads every passage.
    """
    index = await asyncio.to_thread(load_index, directory)
    if client is None:
        client = shared_client()
        client.check_available()
    embedding = await client.embed([query])
    search_kwargs = {"keep": keep, "top_k": 100}
    if document_keys is not None:
        search_kwargs["document_keys"] = document_keys
    if row_scope is not None:
        search_kwargs["row_scope"] = row_scope
    rows = await asyncio.to_thread(index.search, embedding, **search_kwargs)
    return rows, client


async def rank_candidates(
    query: str,
    directory: Path,
    fts: list[dict[str, Any]],
    keep: Any,
    *,
    in_scope: set[str] | None = None,
    secondary_keys: set[str] | None = None,
    secondary_label_weight: float = 1.0,
    document_keys: list[str] | None = None,
    row_scope: Any = None,
    client: Any = None,
    timeout: float | None = None,
    dense: Awaitable[tuple[list[dict[str, Any]], Any]] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Any dense/rerank failure restores the original FTS ranking, not partial RRF.

    ``dense`` is a ``recall_dense`` already started with the same filters; without it the dense
    recall runs here.
    """
    try:
        async with asyncio.timeout(timeout):
            if dense is None:
                dense = recall_dense(
                    query,
                    directory,
                    keep,
                    document_keys=document_keys,
                    row_scope=row_scope,
                    client=client,
                )
            nearest, client = await dense
            for row in nearest:
                if in_scope is not None and row.get("document_key") not in in_scope:
                    row["backfill"] = True
            fused = reciprocal_rank_fusion([fts, nearest], limit=200)
            # A back-fill hit never displaces an in-discipline hit at the rerank cut.
            fused.sort(key=lambda row: bool(row.get("backfill")))
            ranked = await client.rerank(query, dedup_by_content(fused)[:RERANK_POOL])
            secondary = secondary_keys or set()
            if secondary_label_weight != 1.0:
                for row in ranked:
                    if row.get("document_key") in secondary:
                        # Read again by the course-book ordering, which re-sorts by score.
                        row["rank_weight"] = secondary_label_weight

            def sort_key(row: dict[str, Any]) -> tuple[bool, bool, float]:
                score = row.get("score")
                weighted = (
                    float(score) * secondary_label_weight
                    if score is not None and row.get("document_key") in secondary
                    else float(score or 0.0)
                )
                return (bool(row.get("backfill")), score is None, -weighted)

            ranked.sort(key=sort_key)
            return ranked, None
    except HybridUnavailable as exc:
        code = str(exc) if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", str(exc)) else "hybrid_failed"
    except TimeoutError:
        code = "hybrid_deadline"
    except FtsStorageError:
        code = "dense_index_invalid"
    except sqlite3.DatabaseError as exc:
        code = (
            "dense_index_invalid"
            if getattr(exc, "sqlite_errorcode", None)
            in {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_SCHEMA}
            else "hybrid_failed"
        )
    except Exception:
        code = "hybrid_failed"
    logger.warning("kb_hybrid_degraded code=%s", code)
    return [dict(row, score=None) for row in fts], code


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
    from deeptutor.services.rag.pipelines.library_search.pipeline import (
        _COVERAGE_ERRORS,
        _coverage_summary,
        _error_result,
    )

    config = pipeline._configure()
    settings = HybridConfig.from_env()
    deadline = time.monotonic() + config.search_timeout_seconds
    kb_dir = resolve_kb_dir(pipeline.kb_base_dir, kb_name)
    version = await asyncio.to_thread(latest_ready_provider_version, kb_dir, "library_search")
    if version is None:
        version = await asyncio.to_thread(latest_published_fulltext_index_version, kb_dir)
    directory = Path(str(version["storage_path"])) if version else None
    coverage = await asyncio.to_thread(audit_kb_coverage, kb_dir, storage_dir=directory)
    if directory is None or not can_search(coverage):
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
    ChunkRefReader.prewarm(directory)
    own = await OwnLibraries.open(own_libraries or {})
    held_here, held_unread = await _all_held_contents(
        excluded, [*own.directories, directory], remember=directory
    )
    is_held = _held_test(excluded, held_here | set(held_hashes))
    held_hits: set[str] = set()
    searched_keys = document_keys
    if coverage.get("stale_document_count"):
        # A deleted file is still in the index.
        present, _, _ = await asyncio.to_thread(indexed_and_unread_documents, kb_dir, directory)
        searched_keys = [key for key in present if document_keys is None or key in document_keys]
    documents = set(searched_keys) if searched_keys is not None else None

    def keep(row: dict[str, Any]) -> bool:
        if (documents is not None and row.get("document_key") not in documents) or (
            row_scope is not None and row_scope.blocks(row)
        ):
            return False
        if is_held(row):
            held_hits.add(ChunkIdentity.of(row)[0])
            return False
        return True

    question = QueryText(query)
    writers, warnings = pipeline._lane_writer_map(config)
    given = GivenDiscipline.of(discipline)
    catalog, discipline_status = pipeline._scope_setup(config, kb_name, document_keys, given)
    weights = doc_multipliers(kb_dir, kb_base_dir=Path(pipeline.kb_base_dir), kb_name=kb_name)
    runner = (
        partial(pipeline._fts_queries, doc_weights=weights) if weights else pipeline._fts_queries
    )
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
    planned, book_langs = await asyncio.gather(
        concept_plan(pipeline, query, intent, config, writers),
        book_languages(pipeline, directory, document_keys),
    )
    coverage_plan = planned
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
    # The dense recall waits for no full-text hit: it runs while the queries are written and run.
    dense = asyncio.create_task(
        recall_dense(query, directory, keep, document_keys=searched_keys, row_scope=row_scope)
    )
    # Its failure is read by the ranking; a search that ends before that leaves it unread.
    dense.add_done_callback(lambda task: task.cancelled() or task.exception())
    try:
        await _run_queries(lanes, executor, deadline)
        fts_lists = [rows for lane in lanes for _, rows in lane.state.fts_hits]
        need_more = intent is not None and intent.intent_id in NEED_MORE_INTENTS
        if planned.concepts or need_more:
            planned = planned.with_lane_queries(executor.executed_queries)
            fts_lists.extend(await plan_hits(planned, executor))
        scope_keys = executor.scope_keys if isinstance(executor, DisciplineFtsExecutor) else None
        located, figure_locator, position_trace = await locator_hits(
            pipeline, directory, query, scope_keys or searched_keys
        )
        fts_lists.append([row for row in located if keep(row)])
        fts = reciprocal_rank_fusion(fts_lists, limit=100)
        if isinstance(executor, DisciplineFtsExecutor):
            backfill = await executor.backfill(executor.executed_queries, len(fts), deadline)
            fts += reciprocal_rank_fusion(
                [rows for _, rows in backfill], limit=max(0, 100 - len(fts))
            )
    except BaseException:
        dense.cancel()
        raise
    # Preserve time for response assembly instead of losing FTS to retry waits.
    rank_seconds = max(0, deadline - time.monotonic() - min(1, config.search_timeout_seconds * 0.1))
    textbook_ranking = asyncio.create_task(
        rank_candidates(
            query,
            directory,
            fts,
            keep,
            in_scope=set(executor.scope_keys)
            if isinstance(executor, DisciplineFtsExecutor) and executor.scope_keys
            else None,
            secondary_keys=(
                set(executor.catalog.secondary_keys_for(executor.scope))
                if isinstance(executor, DisciplineFtsExecutor) and executor.scope is not None
                else None
            ),
            secondary_label_weight=config.secondary_label_weight,
            document_keys=searched_keys,
            row_scope=row_scope,
            timeout=rank_seconds,
            dense=dense,
        )
    )
    try:
        own_result = await own.search(
            pipeline,
            query,
            executor.executed_queries,
            is_held=is_held,
            translated=_translated(question, executor.executed_queries),
            timeout=rank_seconds,
            textbook=textbook_ranking,
        )
        ranked, failure = await textbook_ranking
    finally:
        textbook_ranking.cancel()
        dense.cancel()
    selected = dedup_by_content(ranked)[:top_k]
    for row in selected:
        row["_concepts"] = matched_concepts(coverage_plan, row)
    concept_coverage = pipeline._public_concept_coverage(planned, {}, ranked, selected)
    try:
        await asyncio.to_thread(pipeline._attach_section_headers, directory, selected)
    except Exception:
        warnings.append("optional_metadata_unavailable")
    sources = [pipeline._source(row) for row in selected]
    scores = [row["score"] for row in selected if row.get("score") is not None]
    best = max(scores, default=None)
    degraded = best is None or best < settings.web_threshold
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
                "threshold": settings.web_threshold,
            },
            "calibration": "unavailable" if failure else "bge_reranker",
            "degraded": degraded,
            "warnings": [
                *warnings,
                *(warning for lane in lanes for warning in lane.state.warnings),
                *([failure] if failure else []),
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
