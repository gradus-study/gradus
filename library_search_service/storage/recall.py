"""Full-text recall and passage hydration through registry-owned stores."""

from __future__ import annotations

from functools import partial
import json
from typing import Any

from library_search_service.contracts import KeywordQuery, SearchRequest
from library_search_service.storage import fulltext
from library_search_service.storage.library import LibraryRegistry


class StorageUnavailable(RuntimeError):
    """A storage operation failed without exposing a file location."""


def _read(registry: LibraryRegistry, label: str, action: Any) -> Any:
    import sqlite3

    try:
        store = registry.open(label, create=False, read_only=True)
        try:
            return action(store)
        finally:
            store.close()
    except (sqlite3.Error, fulltext.FtsStorageError, ValueError, TypeError):
        raise StorageUnavailable("Library storage is unavailable.") from None


def _hydrate(store: Any, ids: list[str] | None = None) -> list[dict[str, Any]]:
    clauses = "" if ids is None else "WHERE p.chunk_id IN (SELECT value FROM json_each(?))"
    parameters = [] if ids is None else [json.dumps(ids)]
    rows = store.connection.execute(
        f"""SELECT c.*, p.chunk_id AS public_id, p.document_key AS service_document_key,
                   p.row_id AS service_row_id,
                   p.vector_pending, d.vector_enabled,
                   (SELECT count(*) FROM chunks AS earlier
                    WHERE earlier.document_key=c.document_key AND earlier.id<c.id) AS ordinal
            FROM chunks AS c JOIN library_passages AS p ON p.internal_chunk_id=c.id
            JOIN library_documents AS d ON d.document_key=p.document_key {clauses}
            ORDER BY c.id""",
        parameters,
    )
    result = []
    for raw in rows:
        row = dict(raw)
        legacy_document_key = row["document_key"]
        row.update(
            chunk_id=row.pop("public_id"),
            document_key=row.pop("service_document_key"),
            library_id=store.label,
            block_ids=json.loads(row["block_ids"]),
            score=None,
            metadata={},
        )
        row["visual_asset_ids"] = [
            str(visual[0])
            for visual in store.connection.execute(
                """SELECT asset_id FROM visual_blocks
                   WHERE document_key=? AND source_digest=?
                     AND block_id IN (SELECT value FROM json_each(?))
                   ORDER BY block_order, asset_id""",
                (
                    legacy_document_key,
                    row["source_digest"],
                    json.dumps(row["block_ids"]),
                ),
            )
        ]
        result.append(row)
    return result


def read_passages(
    registry: LibraryRegistry, labels: list[str], ids: list[str]
) -> list[dict[str, Any]]:
    """Read selected stable identities without opening any caller-supplied path."""
    if not ids:
        return []
    return [row for label in labels for row in _read(registry, label, partial(_hydrate, ids=ids))]


def keyword(
    registry: LibraryRegistry,
    label: str,
    query: KeywordQuery,
    request: SearchRequest,
    recall_count: int | None = None,
    *,
    strip_stopwords: bool = True,
) -> list[dict[str, Any]]:
    """Apply document scope, exclusions, and weights in SQL before FTS5's LIMIT cut."""
    allowed = request.document_keys or None
    if query.document_keys is not None:
        allowed = [key for key in query.document_keys if allowed is None or key in allowed]
    if request.required_document_keys is not None:
        allowed = [
            key for key in request.required_document_keys if allowed is None or key in allowed
        ]
    if allowed == []:
        return []

    def recall(store: Any) -> list[dict[str, Any]]:
        scoped_ids = (
            set(allowed or ())
            | set(query.document_weights)
            | set(request.exclude_document_keys)
            | set(request.exclude_pages)
        )
        if request.page_document_key is not None:
            scoped_ids.add(request.page_document_key)
        legacy_by_service: dict[str, str] = {}
        if scoped_ids:
            rows = store.connection.execute(
                """SELECT DISTINCT p.document_key, c.document_key
                   FROM library_passages AS p
                   JOIN chunks AS c ON c.id=p.internal_chunk_id
                   WHERE p.document_key IN (SELECT value FROM json_each(?))""",
                (json.dumps(sorted(scoped_ids)),),
            )
            legacy_by_service = {str(service): str(legacy) for service, legacy in rows}
        if allowed is not None:
            fts_allowed = [legacy_by_service[key] for key in allowed if key in legacy_by_service]
            if not fts_allowed:
                return []
        else:
            fts_allowed = None
        page_bounded = request.page_index_start is not None or request.page_index_end is not None
        fts_page_doc: str | None = None
        if page_bounded and request.page_document_key is not None:
            fts_page_doc = legacy_by_service.get(request.page_document_key)
            if fts_page_doc is None:
                return []
        fts_excluded_docs = [
            legacy_by_service[key]
            for key in request.exclude_document_keys
            if key in legacy_by_service
        ]
        fts_excluded_pages = {
            legacy_by_service[key]: [
                (bounds.page_index_start, bounds.page_index_end) for bounds in ranges
            ]
            for key, ranges in request.exclude_pages.items()
            if key in legacy_by_service and ranges
        }
        excluded_internal: set[int] = set()
        if request.exclude_chunk_ids:
            excluded_internal = {
                int(row[0])
                for row in store.connection.execute(
                    """SELECT internal_chunk_id FROM library_passages
                       WHERE chunk_id IN (SELECT value FROM json_each(?))""",
                    (json.dumps(request.exclude_chunk_ids),),
                )
            }
        fts_weights = {
            legacy_by_service[key]: weight
            for key, weight in query.document_weights.items()
            if key in legacy_by_service
        }
        hits = fulltext.search_database(
            store.path,
            query.query,
            top_k=query.recall_count if recall_count is None else recall_count,
            document_keys=fts_allowed,
            excluded_chunk_ids=excluded_internal or None,
            excluded_documents=fts_excluded_docs or None,
            excluded_pages=fts_excluded_pages or None,
            page_document_key=fts_page_doc,
            page_index_start=request.page_index_start,
            page_index_end=request.page_index_end,
            doc_weights=fts_weights,
            strip_stopwords=strip_stopwords,
        )
        if not hits:
            return []
        internal = [int(hit["chunk_id"]) for hit in hits]
        identities = [
            str(row[0])
            for row in store.connection.execute(
                """SELECT chunk_id FROM library_passages
                   WHERE internal_chunk_id IN (SELECT value FROM json_each(?))""",
                (json.dumps(internal),),
            )
        ]
        by_id = {row["id"]: row for row in _hydrate(store, identities)}
        return [
            dict(by_id[hit["chunk_id"]], bm25_score=hit["score"])
            for hit in hits
            if hit["chunk_id"] in by_id
        ]

    return _read(registry, label, recall)


def vector_metadata(registry: LibraryRegistry, label: str) -> tuple[bool, str | None]:
    """Return whether vectors are enabled and which configured model produced them."""

    def read(store: Any) -> tuple[bool, str | None]:
        enabled = store.connection.execute(
            "SELECT 1 FROM library_documents WHERE vector_enabled=1 LIMIT 1"
        ).fetchone()
        model = store.connection.execute(
            "SELECT model_id FROM library_vector_parameters WHERE singleton=1"
        ).fetchone()
        return enabled is not None, str(model[0]) if model else None

    return _read(registry, label, read)
