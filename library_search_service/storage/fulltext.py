"""Full-text recall scored directly with SQLite FTS5 native ``bm25()``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from library_search_service.storage.tokenizer import fts_expression, tokenize

BUSY_TIMEOUT_MS = 5000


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
) -> list[dict[str, Any]]:
    """Search candidates in SQLite FTS5 first, then hydrate only the selected rows.

    Matching is AND first, then OR to fill ``top_k``. Scoring uses SQLite FTS5's
    native ``bm25(chunks_fts)`` (negated so higher is better). Document scope,
    row exclusions, and ``doc_weights`` are applied in SQL before ``LIMIT``.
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
        )
    finally:
        connection.close()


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
) -> list[dict[str, Any]]:
    """:func:`search_database` on an open index, which the caller closes."""
    tokens = list(dict.fromkeys(tokenize(query)))
    if not tokens or top_k <= 0:
        return []
    base_excluded = set(excluded_chunk_ids) if excluded_chunk_ids else set()
    candidates = _ranked_candidates(
        connection,
        fts_expression(tokens),
        limit=top_k,
        document_keys=document_keys,
        excluded_chunk_ids=base_excluded or None,
        excluded_documents=excluded_documents,
        excluded_pages=excluded_pages,
        page_document_key=page_document_key,
        page_index_start=page_index_start,
        page_index_end=page_index_end,
        doc_weights=doc_weights,
    )
    and_count = len(candidates)
    if len(candidates) < top_k:
        existing = base_excluded | {rowid for rowid, _, _ in candidates}
        candidates.extend(
            _ranked_candidates(
                connection,
                fts_expression(tokens, any_term=True),
                limit=top_k - len(candidates),
                document_keys=document_keys,
                excluded_chunk_ids=existing or None,
                excluded_documents=excluded_documents,
                excluded_pages=excluded_pages,
                page_document_key=page_document_key,
                page_index_start=page_index_start,
                page_index_end=page_index_end,
                doc_weights=doc_weights,
            )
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
    for position, (rowid, score, raw_score) in enumerate(candidates):
        row = rows.get(rowid)
        if row is None:
            continue
        weight = float(doc_weights.get(str(row[2]), 1.0)) if doc_weights else None
        results.append(
            {
                **_passage(row),
                "snippet": _snippet(row[9], tokens),
                "score": round(score, 6),
                # AND rows (every term matched) rank before OR-fill rows.
                "match_stage": "AND" if position < and_count else "OR",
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
