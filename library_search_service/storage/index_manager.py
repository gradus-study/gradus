"""Startup loading and status for each label's in-memory vector index."""

from __future__ import annotations

import sqlite3
from threading import RLock
from typing import Any, Callable

import numpy as np

from library_search_service.contracts import LibraryStatus
from library_search_service.storage.library import LibraryRegistry, content_fingerprint
from library_search_service.storage.vectors import append_faiss_codes, load_faiss_index, search


class VectorIndexManager:
    """Load all known label indexes while keeping corrupt labels isolated."""

    def __init__(self, registry: LibraryRegistry) -> None:
        self.registry = registry
        self._lock = RLock()
        self._native_lock = RLock()
        self._loading = True
        self._indexes: dict[str, tuple[Any, dict[int, str]]] = {}
        self._failures: dict[str, str] = {}

    @property
    def service_state(self) -> str:
        """Return the contract-level preload state."""
        with self._lock:
            return "loading" if self._loading else "ready"

    def load_all(self) -> None:
        """Load each label independently and finish startup even when one is corrupt."""
        with self._native_lock:
            self._load_all()

    def _load_all(self) -> None:
        try:
            for label in self.registry.labels():
                try:
                    store = self.registry.open(label, create=False)
                    try:
                        enabled = store.connection.execute(
                            "SELECT count(*) FROM library_documents WHERE vector_enabled=1"
                        ).fetchone()[0]
                        if not enabled:
                            continue
                        parameters = store.connection.execute(
                            "SELECT 1 FROM library_vector_parameters WHERE singleton=1"
                        ).fetchone()
                        if parameters is None:
                            with self._lock:
                                self._failures[label] = "vector_index_missing"
                            continue
                        index = load_faiss_index(store.connection)
                    finally:
                        store.close()
                except sqlite3.OperationalError as exc:
                    reason = (
                        "vector_index_missing"
                        if "no such table" in str(exc).lower()
                        else "vector_index_corrupt"
                    )
                    with self._lock:
                        self._failures[label] = reason
                except (
                    FileNotFoundError,
                    ValueError,
                    RuntimeError,
                    TypeError,
                    sqlite3.DatabaseError,
                ):
                    with self._lock:
                        self._failures[label] = "vector_index_corrupt"
                else:
                    with self._lock:
                        self._indexes[label] = index
        finally:
            with self._lock:
                self._loading = False

    def get(self, label: str) -> tuple[Any, dict[int, str]] | None:
        """Return one loaded index, if startup validated it."""
        with self._lock:
            return self._indexes.get(label)

    def search(self, label: str, queries: np.ndarray, limit: int) -> list[list[tuple[str, float]]]:
        """Keep native scans separate from mutations of the same in-memory index."""
        with self._native_lock:
            index, identities = self._indexes[label]
            return search(index, identities, queries, limit)

    def write(self, labels: list[str], operation: Callable[..., Any], *args: Any) -> Any:
        """Publish a committed write and its vector delta before another native scan."""
        with self._native_lock:
            try:
                return operation(*args)
            finally:
                for label in labels:
                    self._update(label)

    def _update(self, label: str) -> None:
        try:
            store = self.registry.open(label, create=False)
            try:
                parameters = store.connection.execute(
                    "SELECT 1 FROM library_vector_parameters WHERE singleton=1"
                ).fetchone()
                if parameters is None:
                    return
                if label not in self._indexes:
                    self._indexes[label] = load_faiss_index(store.connection, empty=True)
                index, identities = self._indexes[label]
                valid = {
                    int(row[0])
                    for row in store.connection.execute(
                        """SELECT p.row_id FROM library_passages AS p
                           JOIN library_documents AS d ON d.document_key=p.document_key
                           JOIN library_vectors AS v ON v.row_id=p.row_id AND v.chunk_id=p.chunk_id
                           WHERE d.vector_enabled=1 AND p.vector_pending=0
                             AND v.content_fingerprint=p.content_fingerprint"""
                    )
                }
                removed = set(identities) - valid
                if removed:
                    index.remove_ids(np.array(sorted(removed), dtype=np.int64))
                    for row_id in removed:
                        del identities[row_id]
                if not identities:
                    # An empty move destination can adopt the source's quantizer.
                    index, identities = load_faiss_index(store.connection, empty=True)
                    self._indexes[label] = index, identities
                added = valid - set(identities)
                if added:
                    append_faiss_codes(store.connection, index, identities, sorted(added))
            finally:
                store.close()
        except (FileNotFoundError, ValueError, RuntimeError, TypeError, sqlite3.DatabaseError):
            with self._lock:
                self._indexes.pop(label, None)
                self._failures[label] = "vector_index_corrupt"
        else:
            self._failures.pop(label, None)

    def statuses(self, labels: list[str] | None = None) -> list[LibraryStatus]:
        """Build contract status rows from current database contents."""
        selected = self.registry.labels() if not labels else labels
        results: list[LibraryStatus] = []
        with self._lock:
            loading = self._loading
            loaded = set(self._indexes)
            failures = dict(self._failures)
        for label in selected:
            results.append(self._status(label, loading, label in loaded, failures.get(label)))
        return results

    def _status(
        self, label: str, loading: bool, loaded: bool, failure: str | None
    ) -> LibraryStatus:
        try:
            store = self.registry.open(label, create=False, read_only=True)
        except FileNotFoundError:
            return _status_row(label, "missing", "vector_index_missing")
        try:
            connection = store.connection
            document_count = int(
                connection.execute("SELECT count(*) FROM library_documents").fetchone()[0]
            )
            enabled = int(
                connection.execute(
                    "SELECT count(*) FROM library_documents WHERE vector_enabled=1"
                ).fetchone()[0]
            )
            enabled_documents = {
                str(row[0])
                for row in connection.execute(
                    "SELECT document_key FROM library_documents WHERE vector_enabled=1"
                )
            }
            incomplete: set[str] = set()
            for (
                document_key,
                stored_fingerprint,
                vector_fingerprint,
                content,
                vector_pending,
            ) in connection.execute(
                """SELECT p.document_key, p.content_fingerprint, v.content_fingerprint, c.content,
                          p.vector_pending
                   FROM library_passages AS p
                   JOIN chunks AS c ON c.id=p.internal_chunk_id
                   LEFT JOIN library_vectors AS v ON v.row_id=p.row_id AND v.chunk_id=p.chunk_id
                   WHERE p.document_key IN
                     (SELECT document_key FROM library_documents WHERE vector_enabled=1)"""
            ):
                current = content_fingerprint(str(content))
                if vector_pending or stored_fingerprint != current or vector_fingerprint != current:
                    incomplete.add(str(document_key))
            complete = len(enabled_documents - incomplete)
            if loading:
                vector_state, reason = "loading", "service_loading"
            elif failure:
                vector_state = "corrupt" if failure == "vector_index_corrupt" else "missing"
                reason = failure
            elif not enabled:
                vector_state, reason = "disabled", "none"
            elif loaded:
                vector_state = "ready" if complete == enabled else "backfilling"
                reason = "none" if vector_state == "ready" else "vector_index_missing"
            else:
                vector_state, reason = "missing", "vector_index_missing"
            schema = int(connection.execute("PRAGMA user_version").fetchone()[0])
            has_chunks = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'"
            ).fetchone()
            return LibraryStatus(
                library_id=label,
                vector_state=vector_state,
                reason_code=reason,
                last_updated_at=None,
                clipped_ratio=None,
                operation_id=None,
                fulltext_available=has_chunks is not None,
                fulltext_version=None,
                fulltext_schema_version=schema if has_chunks else None,
                document_count=document_count,
                vector_documents_disabled=document_count - enabled,
                vector_documents_complete=complete,
                vector_documents_backfilling=max(0, enabled - complete),
            )
        except (sqlite3.Error, ValueError, TypeError):
            return _status_row(label, "corrupt", "vector_index_corrupt")
        finally:
            store.close()


def _status_row(label: str, state: str, reason: str) -> LibraryStatus:
    return LibraryStatus(
        library_id=label,
        vector_state=state,
        reason_code=reason,
        last_updated_at=None,
        clipped_ratio=None,
        operation_id=None,
        fulltext_available=False,
        fulltext_version=None,
        fulltext_schema_version=None,
        document_count=0,
        vector_documents_disabled=0,
        vector_documents_complete=0,
        vector_documents_backfilling=0,
    )
