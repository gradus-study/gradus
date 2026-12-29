"""Full-text recall scored directly with SQLite FTS5 native ``bm25()``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from library_search_service.storage.tokenizer import (
    fts_expression,
    query_tokens,
    tokenize,
)

BUSY_TIMEOUT_MS = 5000
LARGE_CORPUS_ROW_THRESHOLD = 1000
# Constant posting-list bounds independent of total corpus size so the OR
# fallback stays bounded even at 10x library scale.
OR_FALLBACK_MAX_DF = 80_000
OR_FALLBACK_CANDIDATE_CAP = 20_000
OR_FALLBACK_MAX_PAIRS = 6


class FtsStorageError(RuntimeError):
    """A storage failure must never become an empty search result."""


def assert_current_schema(connection: sqlite3.Connection) -> None:
    if connection.execute("PRAGMA user_version").fetchone()[0] != 9:
        raise FtsStorageError("Full-text schema is incompatible.")


def connect_database(
    path: Path, *, read_only: bool = False, immutable: bool = False
) -> sqlite3.Connection:
    """Open an FTS connection with explicit contention and durability settings.

    ``immutable`` (read-only only) promises the database file will not change
    while the connection is open. SQLite then reads it without the journal
    sidecars a WAL database otherwise creates (``-wal``/``-shm``), so a
    diagnostic reader leaves the index directory exactly as it found it. It is
    off by default: live readers must still see a writer's WAL.
    """
    target = Path(path)
    connection: sqlite3.Connection | None = None
    try:
        if read_only:
            query = "mode=ro&immutable=1" if immutable else "mode=ro"
            connection = sqlite3.connect(
                f"{target.resolve().as_uri()}?{query}",
                uri=True,
                timeout=5,
            )
        else:
            connection = sqlite3.connect(target, timeout=5)
        connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        if not read_only:
            mode = connection.execute("PRAGMA journal_mode=DELETE").fetchone()
            if not mode or str(mode[0]).lower() != "delete":
                raise FtsStorageError(f"Could not enable SQLite rollback journal for {target}.")
        # Force SQLite to validate the file header before returning the connection.
        connection.execute("PRAGMA data_version").fetchone()
        return connection
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()
        raise FtsStorageError(f"Could not open fulltext_index database {target}: {exc}") from exc
    except FtsStorageError:
        if connection is not None:
            connection.close()
        raise


def _ranked_candidates(
    connection: sqlite3.Connection,
    expression: str,
    *,
    limit: int,
    document_keys: Sequence[str] | None = None,
    excluded_chunk_ids: set[int] | None = None,
    excluded_documents: Sequence[str] | None = None,
    excluded_pages: Mapping[str, Sequence[tuple[int, int]]] | None = None,
    page_document_key: str | None = None,
    page_index_start: int | None = None,
    page_index_end: int | None = None,
    doc_weights: Mapping[str, float] | None = None,
) -> list[tuple[int, float, float]]:
    """Return ``(rowid, weighted_score, raw_score)`` ordered in SQL before ``LIMIT``.

    SQLite FTS5 ``bm25()`` returns negative values (more negative is a better
    match); negating produces positive scores where larger is better.
    """
    if limit <= 0:
        return []
    has_weights = bool(doc_weights)
    active_excluded_pages = {
        doc_key: ranges for doc_key, ranges in (excluded_pages or {}).items() if ranges
    }
    page_bounded = page_index_start is not None or page_index_end is not None
    needs_chunks_join = bool(active_excluded_pages) or page_bounded

    ctes: list[str] = []
    params: list[Any] = []
    if has_weights:
        ctes.append("weights(document_key, weight) AS (SELECT key, value FROM json_each(?))")
        params.append(json.dumps({str(key): float(value) for key, value in doc_weights.items()}))

    score_expr = (
        "(-bm25(chunks_fts)) * COALESCE(w.weight, 1.0)" if has_weights else "(-bm25(chunks_fts))"
    )
    joins: list[str] = []
    if needs_chunks_join:
        joins.append("LEFT JOIN chunks AS c ON c.id = chunks_fts.rowid")
    if has_weights:
        joins.append("LEFT JOIN weights AS w ON w.document_key = chunks_fts.document_key")

    clauses = ["chunks_fts MATCH ?"]
    params.append(expression)
    if document_keys:
        clauses.append("chunks_fts.document_key IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(list(document_keys)))
    if excluded_documents:
        clauses.append("chunks_fts.document_key NOT IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(list(excluded_documents)))
    if excluded_chunk_ids:
        clauses.append("chunks_fts.rowid NOT IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(int(chunk_id) for chunk_id in excluded_chunk_ids)))
    if page_document_key is not None:
        clauses.append("chunks_fts.document_key = ?")
        params.append(page_document_key)
    if page_bounded:
        clauses.append("c.page_index IS NOT NULL")
        if page_index_start is not None:
            clauses.append("c.page_index >= ?")
            params.append(int(page_index_start))
        if page_index_end is not None:
            clauses.append("c.page_index <= ?")
            params.append(int(page_index_end))
    for doc_key, ranges in active_excluded_pages.items():
        range_checks = " OR ".join("(c.page_index >= ? AND c.page_index <= ?)" for _ in ranges)
        clauses.append(
            f"NOT (chunks_fts.document_key = ? AND (c.page_index IS NULL OR {range_checks}))"
        )
        params.append(doc_key)
        for low, high in ranges:
            params.extend((int(low), int(high)))

    params.append(int(limit))
    cte_sql = f"WITH {', '.join(ctes)} " if ctes else ""
    join_sql = " ".join(joins)
    rows = connection.execute(
        f"""
        {cte_sql}SELECT chunks_fts.rowid, {score_expr} AS score, (-bm25(chunks_fts)) AS raw_score
        FROM chunks_fts
        {join_sql}
        WHERE {" AND ".join(clauses)}
        ORDER BY score DESC, chunks_fts.rowid ASC
        LIMIT ?
        """,
        params,
    ).fetchall()
    return [(int(rowid), float(score), float(raw_score)) for rowid, score, raw_score in rows]


def _snippet(content: str, tokens: list[str], *, radius: int = 120) -> str:
    folded = content.casefold()
    positions = [folded.find(token.casefold()) for token in tokens]
    positions = [position for position in positions if position >= 0]
    center = min(positions) if positions else 0
    start = max(0, center - radius)
    end = min(len(content), center + radius)
    value = re.sub(r"\s+", " ", content[start:end]).strip()
    return ("…" if start else "") + value + ("…" if end < len(content) else "")


def search_database(
    db_path: Path,
    query: str,
    *,
    top_k: int,
    document_keys: list[str] | None = None,
    excluded_chunk_ids: set[int] | None = None,
    excluded_documents: list[str] | None = None,
    excluded_pages: Mapping[str, Sequence[tuple[int, int]]] | None = None,
    page_document_key: str | None = None,
    page_index_start: int | None = None,
    page_index_end: int | None = None,
    doc_weights: Mapping[str, float] | None = None,
    strip_stopwords: bool = True,
) -> list[dict[str, Any]]:
    """Search candidates in SQLite FTS5 first, then hydrate only the selected rows.

    Matching uses a single OR FTS5 query scored with SQLite FTS5's native
    ``bm25(chunks_fts)`` (negated so higher is better). High-frequency English
    stopwords are dropped when at least one content token remains unless
    ``strip_stopwords=False``. Document scope, row exclusions, and
    ``doc_weights`` are applied in SQL before ``LIMIT``.
    """
    if not tokenize(query) or top_k <= 0:
        return []
    connection = connect_database(db_path, read_only=True)
    try:
        assert_current_schema(connection)
        return search_connection(
            connection,
            query,
            top_k=top_k,
            document_keys=document_keys,
            excluded_chunk_ids=excluded_chunk_ids,
            excluded_documents=excluded_documents,
            excluded_pages=excluded_pages,
            page_document_key=page_document_key,
            page_index_start=page_index_start,
            page_index_end=page_index_end,
            doc_weights=doc_weights,
            strip_stopwords=strip_stopwords,
        )
    finally:
        connection.close()


def _bounded_or_candidates(
    connection: sqlite3.Connection,
    expression: str,
    *,
    limit: int,
    candidate_cap: int | None = None,
    document_keys: Sequence[str] | None = None,
    doc_weights: Mapping[str, float] | None = None,
) -> list[tuple[int, float, float]]:
    """Score at most ``candidate_cap`` matching rowids with native ``bm25()``.

    When ``doc_weights`` is non-empty and ``document_keys`` is not already set,
    weighted documents are also scored via a bounded subquery and merged so
    boosted passages at higher rowids are not dropped by the inner ``LIMIT``.
    """
    if limit <= 0:
        return []
    cap = OR_FALLBACK_CANDIDATE_CAP if candidate_cap is None else candidate_cap
    has_weights = bool(doc_weights)
    ctes: list[str] = []
    params: list[Any] = []
    join_sql = ""
    score_expr = "(-bm25(chunks_fts))"
    if has_weights:
        ctes.append("weights(document_key, weight) AS (SELECT key, value FROM json_each(?))")
        params.append(json.dumps({str(key): float(value) for key, value in doc_weights.items()}))
        join_sql = "LEFT JOIN weights AS w ON w.document_key = chunks_fts.document_key"
        score_expr = "(-bm25(chunks_fts)) * COALESCE(w.weight, 1.0)"
    inner_clauses = ["chunks_fts MATCH ?"]
    params.append(expression)
    if document_keys:
        inner_clauses.append(
            "chunks_fts.rowid IN (SELECT id FROM chunks WHERE document_key IN (SELECT value FROM json_each(?)))"
        )
        params.append(json.dumps(list(document_keys)))
    downweighted = (
        [key for key, weight in doc_weights.items() if float(weight) < 1.0]
        if has_weights and not document_keys
        else []
    )
    cte_sql = f"WITH {', '.join(ctes)} " if ctes else ""

    def _run_bounded(exclude_docs: Sequence[str] = ()) -> list[tuple[int, float, float]]:
        run_params = list(params)
        run_clauses = list(inner_clauses)
        if exclude_docs:
            run_clauses.append(
                "chunks_fts.rowid NOT IN (SELECT id FROM chunks WHERE document_key IN (SELECT value FROM json_each(?)))"
            )
            run_params.append(json.dumps(list(exclude_docs)))
        run_params.extend((int(cap), expression, int(limit)))
        fetched = connection.execute(
            f"""
            {cte_sql}SELECT sub.rowid, {score_expr} AS score, (-bm25(chunks_fts)) AS raw_score
            FROM (
                SELECT rowid FROM chunks_fts WHERE {" AND ".join(run_clauses)} LIMIT ?
            ) AS sub
            JOIN chunks_fts ON chunks_fts.rowid = sub.rowid
            {join_sql}
            WHERE chunks_fts MATCH ?
            ORDER BY score DESC, sub.rowid ASC
            LIMIT ?
            """,
            run_params,
        ).fetchall()
        return [(int(rowid), float(score), float(raw_score)) for rowid, score, raw_score in fetched]

    rows = _run_bounded(downweighted) if downweighted else _run_bounded()
    merged: dict[int, tuple[int, float, float]] = {item[0]: item for item in rows}
    if downweighted:
        for item in _run_bounded():
            merged.setdefault(item[0], item)
    if has_weights and (document_keys is None or len(document_keys) > 1):
        allowed = set(document_keys) if document_keys is not None else None
        weighted_docs = [
            key
            for key in sorted(doc_weights, key=lambda key: -float(doc_weights[key]))
            if float(doc_weights[key]) > 1.0 and (allowed is None or key in allowed)
        ]
        if weighted_docs:
            selected_docs = weighted_docs[:cap]
            per_doc_cap = max(1, cap // len(selected_docs))
            remaining = cap
            weighted_rowids: list[int] = []
            for doc_key in selected_docs:
                if remaining <= 0:
                    break
                doc_cap = min(per_doc_cap, remaining)
                remaining -= doc_cap
                doc_rows = connection.execute(
                    """
                    SELECT rowid FROM chunks_fts
                    WHERE chunks_fts MATCH ?
                      AND rowid IN (SELECT id FROM chunks WHERE document_key = ?)
                    LIMIT ?
                    """,
                    (expression, doc_key, int(doc_cap)),
                ).fetchall()
                weighted_rowids.extend(int(row[0]) for row in doc_rows)
            if weighted_rowids:
                unique_rowids = sorted(set(weighted_rowids))
                scored = connection.execute(
                    """
                    WITH weights(document_key, weight) AS (
                        SELECT key, value FROM json_each(?)
                    )
                    SELECT chunks_fts.rowid,
                           (-bm25(chunks_fts)) * COALESCE(w.weight, 1.0) AS score,
                           (-bm25(chunks_fts)) AS raw_score
                    FROM chunks_fts
                    LEFT JOIN weights AS w ON w.document_key = chunks_fts.document_key
                    WHERE chunks_fts MATCH ?
                      AND chunks_fts.rowid IN (SELECT value FROM json_each(?))
                    ORDER BY score DESC, chunks_fts.rowid ASC
                    LIMIT ?
                    """,
                    (
                        json.dumps({key: float(doc_weights[key]) for key in selected_docs}),
                        expression,
                        json.dumps(unique_rowids),
                        int(limit),
                    ),
                ).fetchall()
                for rowid, score, raw_score in scored:
                    merged[int(rowid)] = (int(rowid), float(score), float(raw_score))
    ordered = sorted(merged.values(), key=lambda item: (-item[1], item[0]))
    return ordered[:limit]


def _select_or_tokens(
    connection: sqlite3.Connection,
    tokens: list[str],
    total_rows: int,
    *,
    max_df: int | None = None,
) -> tuple[list[str], list[str]]:
    """Split query tokens into ``(kept_low_df, all_present)`` using a constant DF cap."""
    if total_rows < LARGE_CORPUS_ROW_THRESHOLD or len(tokens) < 2:
        return tokens, tokens
    threshold = OR_FALLBACK_MAX_DF if max_df is None else max_df
    cap = threshold + 1
    kept: list[str] = []
    present: list[str] = []
    for token in tokens:
        expr = fts_expression([token], any_term=True)
        bounded_df = int(
            connection.execute(
                "SELECT count(*) FROM (SELECT 1 FROM chunks_fts WHERE chunks_fts MATCH ? LIMIT ?)",
                (expr, cap),
            ).fetchone()[0]
        )
        if bounded_df == 0:
            continue
        present.append(token)
        if bounded_df <= threshold:
            kept.append(token)
    return kept, present


def _append_unique(
    candidates: list[tuple[int, float, float]],
    seen: set[int],
    rows: Sequence[tuple[int, float, float]],
    limit: int,
) -> None:
    for row in rows:
        if row[0] not in seen:
            candidates.append(row)
            seen.add(row[0])
            if len(candidates) >= limit:
                return


def _has_active_scope(filter_kwargs: Mapping[str, Any]) -> bool:
    return any(
        bool(filter_kwargs.get(key))
        for key in (
            "document_keys",
            "excluded_chunk_ids",
            "excluded_documents",
            "excluded_pages",
        )
    ) or any(
        filter_kwargs.get(key) is not None
        for key in ("page_document_key", "page_index_start", "page_index_end")
    )


def search_connection(
    connection: sqlite3.Connection,
    query: str,
    *,
    top_k: int,
    document_keys: list[str] | None = None,
    excluded_chunk_ids: set[int] | None = None,
    excluded_documents: list[str] | None = None,
    excluded_pages: Mapping[str, Sequence[tuple[int, int]]] | None = None,
    page_document_key: str | None = None,
    page_index_start: int | None = None,
    page_index_end: int | None = None,
    doc_weights: Mapping[str, float] | None = None,
    strip_stopwords: bool = True,
) -> list[dict[str, Any]]:
    """:func:`search_database` on an open index, which the caller closes."""
    tokens = query_tokens(query, strip_stopwords=strip_stopwords)
    if not tokens or top_k <= 0:
        return []
    base_excluded = set(excluded_chunk_ids) if excluded_chunk_ids else set()
    filter_kwargs: dict[str, Any] = {
        "document_keys": document_keys,
        "excluded_chunk_ids": base_excluded or None,
        "excluded_documents": excluded_documents,
        "excluded_pages": excluded_pages,
        "page_document_key": page_document_key,
        "page_index_start": page_index_start,
        "page_index_end": page_index_end,
        "doc_weights": doc_weights,
    }
    total_rows = 0
    if strip_stopwords and len(tokens) > 1:
        total_rows = int(
            connection.execute(
                "SELECT count(*) FROM (SELECT 1 FROM chunks LIMIT ?)",
                (LARGE_CORPUS_ROW_THRESHOLD,),
            ).fetchone()[0]
        )

    large_corpus = strip_stopwords and total_rows >= LARGE_CORPUS_ROW_THRESHOLD and len(tokens) > 1
    candidates: list[tuple[int, float, float]] = []
    seen: set[int] = set()
    if large_corpus:
        _append_unique(
            candidates,
            seen,
            _ranked_candidates(
                connection,
                fts_expression(tokens, any_term=False),
                limit=top_k,
                **filter_kwargs,
            ),
            top_k,
        )
    if len(candidates) < top_k:
        if large_corpus:
            kept, present = _select_or_tokens(connection, tokens, total_rows)
            if kept:
                pruned_rows = _ranked_candidates(
                    connection,
                    fts_expression(kept, any_term=True),
                    limit=top_k,
                    **filter_kwargs,
                )
                if doc_weights and len(kept) < len(present):
                    merged_rows: dict[int, tuple[int, float, float]] = {
                        item[0]: item for item in pruned_rows
                    }
                    weighted_docs = [
                        key for key, weight in doc_weights.items() if float(weight) > 1.0
                    ]
                    if document_keys is not None:
                        allowed_set = set(document_keys)
                        weighted_docs = [key for key in weighted_docs if key in allowed_set]
                    if weighted_docs:
                        present_expr = fts_expression(present, any_term=True)
                        weighted_rows = (
                            _ranked_candidates(
                                connection,
                                present_expr,
                                limit=top_k,
                                **{**filter_kwargs, "document_keys": weighted_docs},
                            )
                            if _has_active_scope(filter_kwargs)
                            else _bounded_or_candidates(
                                connection,
                                present_expr,
                                limit=top_k,
                                document_keys=weighted_docs,
                                doc_weights=doc_weights,
                            )
                        )
                        for item in weighted_rows:
                            merged_rows[item[0]] = item
                        pruned_rows = sorted(
                            merged_rows.values(), key=lambda item: (-item[1], item[0])
                        )
                _append_unique(candidates, seen, pruned_rows, top_k)
                if (
                    len(candidates) < top_k
                    and len(kept) < len(present)
                    and not _has_active_scope(filter_kwargs)
                ):
                    _append_unique(
                        candidates,
                        seen,
                        _bounded_or_candidates(
                            connection,
                            fts_expression(present, any_term=True),
                            limit=top_k,
                            doc_weights=doc_weights,
                        ),
                        top_k,
                    )
            elif present:
                # All terms exceed OR_FALLBACK_MAX_DF: try bounded AND pairs first.
                active_scope = _has_active_scope(filter_kwargs)
                pairs = [
                    (present[i], present[i + 1])
                    for i in range(min(len(present) - 1, OR_FALLBACK_MAX_PAIRS))
                ]
                for first, second in pairs:
                    if len(candidates) >= top_k:
                        break
                    pair_expr = fts_expression([first, second], any_term=False)
                    pair_rows = (
                        _ranked_candidates(connection, pair_expr, limit=top_k, **filter_kwargs)
                        if active_scope
                        else _bounded_or_candidates(
                            connection,
                            pair_expr,
                            limit=top_k,
                            doc_weights=doc_weights,
                        )
                    )
                    _append_unique(candidates, seen, pair_rows, top_k)
                if len(candidates) < top_k and not active_scope:
                    _append_unique(
                        candidates,
                        seen,
                        _bounded_or_candidates(
                            connection,
                            fts_expression(present, any_term=True),
                            limit=top_k,
                            doc_weights=doc_weights,
                        ),
                        top_k,
                    )
            if len(candidates) < top_k and _has_active_scope(filter_kwargs) and present:
                _append_unique(
                    candidates,
                    seen,
                    _ranked_candidates(
                        connection,
                        fts_expression(present, any_term=True),
                        limit=top_k,
                        **filter_kwargs,
                    ),
                    top_k,
                )
        else:
            _append_unique(
                candidates,
                seen,
                _ranked_candidates(
                    connection,
                    fts_expression(tokens, any_term=True),
                    limit=top_k,
                    **filter_kwargs,
                ),
                top_k,
            )
    if not candidates:
        return []
    ids = [rowid for rowid, _, _ in candidates]
    placeholders = ",".join("?" for _ in ids)
    rows = {
        int(row[0]): row
        for row in connection.execute(
            f"""
            SELECT {_PASSAGE_COLUMNS}
            FROM chunks
            WHERE id IN ({placeholders})
            """,
            ids,
        )
    }

    results: list[dict[str, Any]] = []
    for rowid, score, raw_score in candidates:
        row = rows.get(rowid)
        if row is None:
            continue
        weight = float(doc_weights.get(str(row[2]), 1.0)) if doc_weights else None
        results.append(
            {
                **_passage(row),
                "snippet": _snippet(row[9], tokens),
                "score": round(score, 6),
                **(
                    {
                        # The unweighted BM25 beside the weighted score.
                        "bm25_raw": round(raw_score, 6) if weight else None,
                        "doc_weight": weight,
                    }
                    if weight is not None
                    else {}
                ),
            }
        )
    return results


_PASSAGE_COLUMNS = """id, file_name, document_key, source_digest, page, page_label, page_index,
    section, locator_kind, content, block_ids, page_source, alignment_score, alignment_method,
    reference_text"""


def _passage(row: Sequence[Any]) -> dict[str, Any]:
    """One row of ``_PASSAGE_COLUMNS`` as search results carry it."""
    try:
        block_ids = json.loads(row[10])
    except (TypeError, ValueError):
        block_ids = []
    if not isinstance(block_ids, list):
        block_ids = []
    return {
        "chunk_id": int(row[0]),
        "file_name": row[1],
        "document_key": row[2],
        "source_digest": row[3],
        "page": row[4],
        "page_label": row[5],
        "page_index": row[6],
        "section": row[7],
        "locator_kind": row[8],
        "content": row[9],
        "block_ids": [str(block_id) for block_id in block_ids],
        "page_source": row[11],
        "alignment_score": row[12],
        "alignment_method": row[13],
        "reference_text": row[14],
    }
