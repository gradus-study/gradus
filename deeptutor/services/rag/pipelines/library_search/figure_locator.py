"""Figure-number locator.

A question that names a figure number ("图3.1", "图 3-1", "Figure 2-4") gets the
text chunks of every page whose indexed figure carries that number. Labels are
read with ``FigureLabelParser`` and looked up only in the
index's ``visual_labels``; a number the question does not mention is never
queried, so no book is guessed. The rows share the position seats
(``LibrarySearchPipeline.POSITION_RESERVED_MAX``), position rows first, and are
judged by JEV like any other pool member.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import sqlite3
from typing import Any

from deeptutor.services.rag.source_visuals import FigureLabelParser

from .position import _ROW_COLUMNS, chunk_row_from_db


def figure_locator_labels(question: str) -> tuple[str, ...]:
    """Figure labels named in ``question`` (tables excluded), in order, deduplicated."""
    labels: list[str] = []
    for reference in FigureLabelParser.references(question):
        if reference.kind != "figure" or not reference.label:
            continue
        if reference.label not in labels:
            labels.append(reference.label)
    return tuple(labels)


def _row(row: Sequence[Any], label: str) -> dict[str, Any]:
    return {**chunk_row_from_db(row), "figure_label": label}


def figure_locator_rows(
    db_path: Path,
    labels: Sequence[str],
    *,
    limit_per_page: int = 8,
    document_keys: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Page chunks of every indexed figure whose label is in ``labels``.

    Per label: the pages of ``visual_labels`` rows (``kind='figure'``) in every
    document, then that document's page-located chunks of the same source
    digest and page, in ``id`` order, at most ``limit_per_page`` per
    (document, page). Rows have the ``load_exercise_rows`` shape plus
    ``figure_label``. ``document_keys`` (optional) limits the documents.
    """
    wanted = [str(label) for label in labels if str(label)]
    if not wanted or (document_keys is not None and not document_keys):
        return []
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    limit = max(0, int(limit_per_page))
    connection = storage.connect_database(Path(db_path), read_only=True)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    try:
        storage.assert_current_schema(connection)
        # Front-matter visuals (flagged at build time) never locate a page; the
        # table is absent in older indexes, which then filter nothing.
        front_filter = (
            " AND b.asset_id NOT IN "
            "(SELECT asset_id FROM visual_extras WHERE front_matter = 1)"
            if storage.VisualExtrasSchema.exists(connection)
            else ""
        )
        for label in wanted:
            sql = (
                "SELECT DISTINCT l.document_key, l.source_digest, b.page_index "
                "FROM visual_labels AS l JOIN visual_blocks AS b "
                "ON b.asset_id = l.asset_id AND b.document_key = l.document_key "
                "AND b.source_digest = l.source_digest "
                "WHERE l.kind = 'figure' AND l.label_key = ? AND b.page_index IS NOT NULL"
            )
            sql += front_filter
            params: list[Any] = [label]
            if document_keys is not None:
                sql += f" AND l.document_key IN ({','.join('?' for _ in document_keys)})"
                params.extend(str(key) for key in document_keys)
            sql += " ORDER BY l.document_key, b.page_index"
            pages = connection.execute(sql, params).fetchall()
            for document_key, digest, page_index in pages:
                found = connection.execute(
                    f"SELECT {_ROW_COLUMNS} FROM chunks "
                    "WHERE document_key = ? AND source_digest = ? "
                    "AND locator_kind = 'page' AND page_index = ? ORDER BY id LIMIT ?",
                    (document_key, digest, int(page_index), limit),
                ).fetchall()
                for item in found:
                    key = (str(item[2]), int(item[0]))
                    if key in seen:
                        continue
                    seen.add(key)
                    rows.append(_row(item, label))
    except sqlite3.Error:
        raise
    finally:
        connection.close()
    return rows


def merge_reserved(
    position_rows: Sequence[dict[str, Any]],
    figure_rows: Sequence[dict[str, Any]],
    *,
    limit: int,
    preferred_documents: Sequence[str] | None = None,
    per_page: int = 2,
) -> list[dict[str, Any]]:
    """Position rows, then figure rows, deduplicated by (document, chunk id), capped.

    Figure rows are book-aware. Each book keeps its own candidates (at most
    ``per_page`` chunks per page, in index order). Books are ordered by relevance to the
    current query: their best rank in the current FTS ranking (``_book_rank`` on the rows,
    lower is better); books without a rank come after, by document key. Seats are then dealt
    round-robin in that order, so no single book (and no alphabetical accident) fills every
    seat. Documents in ``preferred_documents`` (the question's scope, when it has one) are
    served alone when present.
    """
    cap = max(0, int(limit))
    if cap == 0:
        return []
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, Any]] = set()
    for row in position_rows:
        key = (str(row.get("document_key") or ""), row.get("chunk_id"))
        if key in seen or len(merged) >= cap:
            continue
        seen.add(key)
        merged.append(row)
    by_book: dict[str, list[dict[str, Any]]] = {}
    page_counts: dict[tuple[str, Any], int] = {}
    best_rank: dict[str, float] = {}
    for row in figure_rows:
        document = str(row.get("document_key") or "")
        key = (document, row.get("chunk_id"))
        if key in seen:
            continue
        seen.add(key)
        page_key = (document, row.get("page_index"))
        if page_counts.get(page_key, 0) >= max(1, int(per_page)):
            continue
        page_counts[page_key] = page_counts.get(page_key, 0) + 1
        by_book.setdefault(document, []).append(row)
        rank = row.get("_book_rank")
        if isinstance(rank, (int, float)) and not isinstance(rank, bool):
            best_rank[document] = min(best_rank.get(document, float("inf")), float(rank))
    scoped = [str(d) for d in (preferred_documents or ()) if str(d) in by_book]
    order = scoped or sorted(by_book, key=lambda d: (best_rank.get(d, float("inf")), d))
    queues = {d: list(by_book[d]) for d in order}
    while len(merged) < cap and any(queues.values()):
        for book in order:
            if queues[book] and len(merged) < cap:
                merged.append(queues[book].pop(0))
    return merged


__all__ = ["figure_locator_labels", "figure_locator_rows", "merge_reserved"]
