"""Startup loading and status for each label's in-memory vector index."""

from __future__ import annotations

from contextlib import ExitStack
import sqlite3
from threading import RLock
from typing import Any, Callable

import numpy as np

from library_search_service.contracts import LibraryStatus
from library_search_service.storage.library import LibraryRegistry
from library_search_service.storage.vectors import (
    apply_faiss_codes,
    load_faiss_index,
    read_faiss_codes,
    search,
)


class VectorIndexManager:
    """Load all known label indexes while keeping corrupt labels isolated."""

    def __init__(self, registry: LibraryRegistry, *, expected_model_id: str | None = None) -> None:
        self.registry = registry
        self.expected_model_id = expected_model_id
        self._lock = RLock()
        self._library_locks: dict[str, RLock] = {}
        self._update_locks: dict[str, RLock] = {}
        self._loading = True
        self._indexes: dict[str, tuple[Any, dict[int, str]]] = {}
        self._index_params: dict[str, tuple[str, bytes, bytes, bytes]] = {}
        self._failures: dict[str, str] = {}

    def _get_lock(self, locks: dict[str, RLock], label: str) -> RLock:
        with self._lock:
            lock = locks.get(label)
            if lock is None:
                lock = RLock()
                locks[label] = lock
            return lock

    def _library_lock(self, label: str) -> RLock:
        """Return the per-library lock guarding in-memory FAISS index access."""
        return self._get_lock(self._library_locks, label)

    def _update_lock(self, label: str) -> RLock:
        """Return the per-library lock serializing delta updates against each other."""
        return self._get_lock(self._update_locks, label)

    @property
    def service_state(self) -> str:
        """Return the contract-level preload state."""
        with self._lock:
            return "loading" if self._loading else "ready"

    def load_all(self) -> None:
        """Load each label independently and finish startup even when one is corrupt."""
        try:
            for label in self.registry.labels():
                with self._update_lock(label):
                    self._load_label(label)
        finally:
            with self._lock:
                self._loading = False

    def _load_label(self, label: str) -> None:
        try:
            store = self.registry.open(label, create=False)
            try:
                enabled = store.connection.execute(
                    "SELECT count(*) FROM library_documents WHERE vector_enabled=1"
                ).fetchone()[0]
                if not enabled:
                    with self._library_lock(label):
                        with self._lock:
                            self._indexes.pop(label, None)
                            self._index_params.pop(label, None)
                            self._failures.pop(label, None)
                    return
                parameters = store.connection.execute(
                    "SELECT model_id, centroid, minima, ranges "
                    "FROM library_vector_parameters WHERE singleton=1"
                ).fetchone()
                if parameters is None:
                    with self._library_lock(label):
                        with self._lock:
                            self._indexes.pop(label, None)
                            self._index_params.pop(label, None)
                            self._failures[label] = "vector_index_missing"
                    return
                params_key = (
                    str(parameters[0]),
                    bytes(parameters[1]),
                    bytes(parameters[2]),
                    bytes(parameters[3]),
                )
                index = load_faiss_index(store.connection)
            finally:
                store.close()
        except sqlite3.OperationalError as exc:
            reason = (
                "vector_index_missing"
                if "no such table" in str(exc).lower()
                else "vector_index_corrupt"
            )
            with self._library_lock(label):
                with self._lock:
                    self._indexes.pop(label, None)
                    self._index_params.pop(label, None)
                    self._failures[label] = reason
        except (
            FileNotFoundError,
            ValueError,
            RuntimeError,
            TypeError,
            sqlite3.DatabaseError,
        ):
            with self._library_lock(label):
                with self._lock:
                    self._indexes.pop(label, None)
                    self._index_params.pop(label, None)
                    self._failures[label] = "vector_index_corrupt"
        else:
            with self._library_lock(label):
                with self._lock:
                    self._indexes[label] = index
                    self._index_params[label] = params_key
                    self._failures.pop(label, None)

    def get(self, label: str) -> tuple[Any, dict[int, str]] | None:
        """Return one loaded index, if startup validated it."""
        with self._lock:
            return self._indexes.get(label)

    def search(self, label: str, queries: np.ndarray, limit: int) -> list[list[tuple[str, float]]]:
        """Keep native scans separate from mutations of the same in-memory index."""
        with self._library_lock(label):
            with self._lock:
                current = self._indexes.get(label)
                if current is None:
                    return [[] for _ in range(len(queries))]
                index, identities = current
            return search(index, identities, queries, limit)

    def delete(self, label: str) -> tuple[bool, int]:
        """Delete durable storage and evict the matching in-memory index atomically."""
        with self._update_lock(label):
            try:
                return self.registry.delete(label)
            finally:
                with self._library_lock(label):
                    with self._lock:
                        self._indexes.pop(label, None)
                        self._index_params.pop(label, None)
                        self._failures.pop(label, None)

    def write(self, labels: list[str], operation: Callable[..., Any], *args: Any) -> Any:
        """Serialize storage writes per label and sync each affected vector index."""
        unique = sorted(set(labels))
        with ExitStack() as locks:
            for label in unique:
                locks.enter_context(self._update_lock(label))
            try:
                return operation(*args)
            finally:
                for label in unique:
                    self._update(label)

    def _update(self, label: str) -> None:
        with self._update_lock(label):
            try:
                store = self.registry.open(label, create=False)
                try:
                    parameters = store.connection.execute(
                        "SELECT model_id, centroid, minima, ranges "
                        "FROM library_vector_parameters WHERE singleton=1"
                    ).fetchone()
                    if parameters is None:
                        with self._library_lock(label):
                            with self._lock:
                                self._indexes.pop(label, None)
                                self._index_params.pop(label, None)
                                self._failures.pop(label, None)
                        return
                    params_key = (
                        str(parameters[0]),
                        bytes(parameters[1]),
                        bytes(parameters[2]),
                        bytes(parameters[3]),
                    )
                    with self._lock:
                        current = self._indexes.get(label)
                        current_params = self._index_params.get(label)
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
                    if current is None or current_params != params_key:
                        new_index = load_faiss_index(store.connection)
                        with self._library_lock(label):
                            with self._lock:
                                self._indexes[label] = new_index
                                self._index_params[label] = params_key
                                self._failures.pop(label, None)
                        return
                    index, identities = current
                    with self._library_lock(label):
                        current_ids = set(identities)
                    removed = current_ids - valid
                    added = valid - current_ids
                    if not removed and not added:
                        with self._lock:
                            self._failures.pop(label, None)
                        return
                    if not (current_ids - removed):
                        # An empty move destination can adopt the source's quantizer.
                        new_index = load_faiss_index(store.connection)
                        with self._library_lock(label):
                            with self._lock:
                                self._indexes[label] = new_index
                                self._index_params[label] = params_key
                                self._failures.pop(label, None)
                        return
                    new_entries = (
                        read_faiss_codes(store.connection, index.d, sorted(added))
                        if added
                        else None
                    )
                finally:
                    store.close()
                with self._library_lock(label):
                    with self._lock:
                        if self._indexes.get(label) is not current:
                            return
                    if removed:
                        index.remove_ids(np.array(sorted(removed), dtype=np.int64))
                        for row_id in removed:
                            identities.pop(row_id, None)
                    if new_entries is not None:
                        apply_faiss_codes(index, identities, *new_entries)
                    with self._lock:
                        self._failures.pop(label, None)
            except (FileNotFoundError, ValueError, RuntimeError, TypeError, sqlite3.DatabaseError):
                with self._library_lock(label):
                    with self._lock:
                        self._indexes.pop(label, None)
                        self._index_params.pop(label, None)
                        self._failures[label] = "vector_index_corrupt"

    def statuses(
        self,
        labels: list[str] | None = None,
        *,
        expected_model_id: str | None = None,
        active_operations: dict[str, str] | None = None,
    ) -> list[LibraryStatus]:
        """Build contract status rows from current database contents."""
        selected = self.registry.labels() if not labels else labels
        model_id = self.expected_model_id if expected_model_id is None else expected_model_id
        operations = active_operations or {}
        results: list[LibraryStatus] = []
        with self._lock:
            loading = self._loading
            loaded = set(self._indexes)
            failures = dict(self._failures)
        for label in selected:
            results.append(
                self._status(
                    label,
                    loading,
                    label in loaded,
                    failures.get(label),
                    model_id,
                    operations.get(label),
                )
            )
        return results

    def _status(
        self,
        label: str,
        loading: bool,
        loaded: bool,
        failure: str | None,
        expected_model_id: str | None = None,
        operation_id: str | None = None,
    ) -> LibraryStatus:
        try:
            store = self.registry.open(label, create=False, read_only=True)
        except FileNotFoundError:
            return _status_row(label, "missing", "vector_index_missing", operation_id=operation_id)
        try:
            connection = store.connection
            tables = {
                str(row[0])
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if not {
                "chunks",
                "library_documents",
                "library_passages",
                "library_vectors",
            }.issubset(tables):
                return _status_row(
                    label, "corrupt", "vector_index_corrupt", operation_id=operation_id
                )
            # Scan passage IDs and probe chunk primary keys, not large text values,
            # so integrity checks stay cheap for libraries with hundreds of thousands of passages.
            if connection.execute(
                """SELECT 1 FROM library_passages AS p
                   LEFT JOIN chunks AS c ON c.id=p.internal_chunk_id
                   WHERE c.id IS NULL LIMIT 1"""
            ).fetchone():
                return _status_row(
                    label, "corrupt", "vector_index_corrupt", operation_id=operation_id
                )
            document_count = int(
                connection.execute("SELECT count(*) FROM library_documents").fetchone()[0]
            )
            enabled = int(
                connection.execute(
                    "SELECT count(*) FROM library_documents WHERE vector_enabled=1"
                ).fetchone()[0]
            )
            incomplete = int(
                connection.execute(
                    """SELECT count(*)
                       FROM library_documents AS d
                       WHERE d.vector_enabled=1
                         AND EXISTS (
                           SELECT 1
                           FROM library_passages AS p
                           LEFT JOIN library_vectors AS v
                             ON v.row_id=p.row_id AND v.chunk_id=p.chunk_id
                           WHERE p.document_key=d.document_key
                             AND (
                               p.vector_pending=1
                               OR v.row_id IS NULL
                               OR v.content_fingerprint != p.content_fingerprint
                             )
                         )"""
                ).fetchone()[0]
            )
            complete = enabled - incomplete
            stored_model_id: str | None = None
            clipped_ratio: float | None = None
            param_columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(library_vector_parameters)")
            }
            if param_columns:
                if "clipped_ratio" in param_columns:
                    param_row = connection.execute(
                        "SELECT model_id, clipped_ratio FROM library_vector_parameters "
                        "WHERE singleton=1"
                    ).fetchone()
                    if param_row is not None:
                        stored_model_id = str(param_row[0])
                        if param_row[1] is not None:
                            clipped_ratio = float(param_row[1])
                else:
                    param_row = connection.execute(
                        "SELECT model_id FROM library_vector_parameters WHERE singleton=1"
                    ).fetchone()
                    if param_row is not None:
                        stored_model_id = str(param_row[0])
            if loading:
                vector_state, reason = "loading", "service_loading"
            elif failure:
                vector_state = "corrupt" if failure == "vector_index_corrupt" else "missing"
                reason = failure
            elif not enabled:
                vector_state, reason = "disabled", "none"
            elif (
                expected_model_id is not None
                and stored_model_id is not None
                and stored_model_id != expected_model_id
            ):
                vector_state, reason = "model_mismatch", "vector_model_mismatch"
            elif loaded:
                vector_state = "ready" if complete == enabled else "backfilling"
                reason = "none" if vector_state == "ready" else "vector_index_missing"
            else:
                vector_state, reason = "missing", "vector_index_missing"
            schema = int(connection.execute("PRAGMA user_version").fetchone()[0])
            return LibraryStatus(
                library_id=label,
                vector_state=vector_state,
                reason_code=reason,
                last_updated_at=None,
                clipped_ratio=clipped_ratio,
                operation_id=operation_id,
                fulltext_available=True,
                fulltext_version=None,
                fulltext_schema_version=schema,
                document_count=document_count,
                vector_documents_disabled=document_count - enabled,
                vector_documents_complete=complete,
                vector_documents_backfilling=incomplete,
            )
        except (sqlite3.Error, ValueError, TypeError):
            return _status_row(label, "corrupt", "vector_index_corrupt", operation_id=operation_id)
        finally:
            store.close()


def _status_row(
    label: str, state: str, reason: str, *, operation_id: str | None = None
) -> LibraryStatus:
    return LibraryStatus(
        library_id=label,
        vector_state=state,
        reason_code=reason,
        last_updated_at=None,
        clipped_ratio=None,
        operation_id=operation_id,
        fulltext_available=False,
        fulltext_version=None,
        fulltext_schema_version=None,
        document_count=0,
        vector_documents_disabled=0,
        vector_documents_complete=0,
        vector_documents_backfilling=0,
    )
