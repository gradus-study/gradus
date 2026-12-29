"""Stored SQ8 codes and FAISS index reconstruction."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import sqlite3
from typing import Any

import faiss
import numpy as np

from library_search_service.storage.library import (
    LibraryRegistry,
    OperationConflict,
    PendingPassage,
)


def _train_ivf_sq8(
    embeddings: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Train an IVF1/SQ8 inner-product index with FAISS and extract its parameters."""
    dimensions = int(embeddings.shape[1])
    quantizer = faiss.IndexFlatIP(dimensions)
    index = faiss.IndexIVFScalarQuantizer(
        quantizer,
        dimensions,
        1,
        faiss.ScalarQuantizer.QT_8bit,
        faiss.METRIC_INNER_PRODUCT,
        True,
    )
    index.train(embeddings)
    centroid = np.ascontiguousarray(quantizer.reconstruct(0), dtype=np.float32)
    trained = np.ascontiguousarray(faiss.vector_to_array(index.sq.trained), dtype=np.float32)
    return centroid, trained[:dimensions].copy(), trained[dimensions:].copy()


def _compute_clipped_ratio(
    embeddings: np.ndarray,
    centroid: np.ndarray,
    minima: np.ndarray,
    ranges: np.ndarray,
) -> float:
    """Return the fraction of vectors clipped by the trained SQ8 bounds."""
    if embeddings.shape[0] == 0:
        return 0.0
    residual = embeddings - centroid
    clipped = np.any((residual < minima) | (residual > minima + ranges), axis=1)
    return float(np.mean(clipped))


def persist_backfill(
    registry: LibraryRegistry,
    label: str,
    pending: list[PendingPassage],
    embeddings: np.ndarray,
    model_id: str,
) -> None:
    """Encode new passages with FAISS SQ8 and ignore superseded snapshots."""
    if not pending:
        return
    store = registry.open(label, create=False)
    try:
        embeddings = np.ascontiguousarray(embeddings, dtype=np.float32)
        with store.transaction() as transaction:
            params_row = transaction.execute(
                """SELECT model_id, centroid, minima, ranges, dimensions
                   FROM library_vector_parameters WHERE singleton=1"""
            ).fetchone()
            has_params = params_row is not None
            if not has_params:
                if (
                    embeddings.ndim != 2
                    or embeddings.shape[0] != len(pending)
                    or embeddings.shape[1] <= 0
                ):
                    raise ValueError("Embedding dimensions do not match the library index.")
                centroid, minima, ranges = _train_ivf_sq8(embeddings)
                store_vector_parameters(
                    transaction,
                    int(embeddings.shape[1]),
                    model_id,
                    centroid,
                    np.vstack((minima, ranges)),
                    clipped_ratio=None,
                )
                index, _ = load_faiss_index(transaction, empty=True)
            else:
                stored_model_id = str(params_row[0])
                if stored_model_id != model_id:
                    raise ValueError("Vector model mismatch; manual rebuild required.")
                index, _ = load_faiss_index(transaction, empty=True)
                centroid = np.frombuffer(params_row[1], dtype=np.float32).copy()
                minima = np.frombuffer(params_row[2], dtype=np.float32).copy()
                ranges = np.frombuffer(params_row[3], dtype=np.float32).copy()
            if embeddings.shape != (len(pending), index.d):
                raise ValueError("Embedding dimensions do not match the library index.")
            codes = index.sa_encode(embeddings)
            committed_indices: list[int] = []
            for idx, (row, code) in enumerate(zip(pending, codes)):
                try:
                    store.commit_passage_code(
                        transaction,
                        row.chunk_id,
                        row.content_fingerprint,
                        code.tobytes(),
                    )
                    committed_indices.append(idx)
                except OperationConflict:
                    # A committed replacement or removal supersedes this snapshot.
                    continue
            if committed_indices:
                committed_ratio = _compute_clipped_ratio(
                    embeddings[committed_indices], centroid, minima, ranges
                )
                transaction.execute(
                    """UPDATE library_vector_parameters
                       SET clipped_ratio=?, updated_at=?
                       WHERE singleton=1""",
                    (committed_ratio, datetime.now(timezone.utc).isoformat()),
                )
    except sqlite3.Error:
        raise RuntimeError("Vector storage is unavailable.") from None
    finally:
        store.close()


def persist_rebuild(
    registry: LibraryRegistry,
    label: str,
    passages: list[PendingPassage],
    embeddings: np.ndarray,
    model_id: str,
    expected_file_id: tuple[int, int] | None = None,
) -> None:
    """Retrain IVF1/SQ8 parameters from scratch and atomically replace all vector codes."""
    store = registry.open(label, create=False)
    try:
        embeddings = np.ascontiguousarray(embeddings, dtype=np.float32)
        with store.transaction() as transaction:
            if expected_file_id is not None:
                try:
                    stat = store.path.stat()
                except FileNotFoundError:
                    return
                if (stat.st_dev, stat.st_ino) != expected_file_id:
                    return
            if not passages:
                transaction.execute("DELETE FROM library_vectors")
                transaction.execute("DELETE FROM library_vector_parameters")
                return
            if (
                embeddings.ndim != 2
                or embeddings.shape[0] != len(passages)
                or embeddings.shape[1] <= 0
            ):
                raise ValueError("Embedding dimensions do not match the library passages.")
            centroid, minima, ranges = _train_ivf_sq8(embeddings)
            store_vector_parameters(
                transaction,
                int(embeddings.shape[1]),
                model_id,
                centroid,
                np.vstack((minima, ranges)),
                clipped_ratio=None,
            )
            transaction.execute("DELETE FROM library_vectors")
            index, _ = load_faiss_index(transaction, empty=True)
            codes = index.sa_encode(embeddings)
            committed_indices: list[int] = []
            for idx, (row, code) in enumerate(zip(passages, codes)):
                try:
                    store.commit_passage_code(
                        transaction,
                        row.chunk_id,
                        row.content_fingerprint,
                        code.tobytes(),
                        require_pending=False,
                    )
                    committed_indices.append(idx)
                except OperationConflict:
                    # A committed replacement or removal supersedes this snapshot.
                    continue
            if committed_indices:
                committed_ratio = _compute_clipped_ratio(
                    embeddings[committed_indices], centroid, minima, ranges
                )
                transaction.execute(
                    """UPDATE library_vector_parameters
                       SET clipped_ratio=?, updated_at=?
                       WHERE singleton=1""",
                    (committed_ratio, datetime.now(timezone.utc).isoformat()),
                )
            else:
                transaction.execute("DELETE FROM library_vector_parameters")
    except sqlite3.Error:
        raise RuntimeError("Vector storage is unavailable.") from None
    finally:
        store.close()


def store_vector_parameters(
    connection: sqlite3.Connection,
    dimensions: int,
    model_id: str,
    centroid: np.ndarray,
    parameters: np.ndarray,
    *,
    clipped_ratio: float | None = None,
) -> None:
    """Persist quantizer metadata without changing any stored vector code."""
    centroid = np.asarray(centroid, dtype=np.float32)
    parameters = np.asarray(parameters, dtype=np.float32)
    if (
        dimensions <= 0
        or centroid.shape != (dimensions,)
        or parameters.shape != (2, dimensions)
        or not np.isfinite(centroid).all()
        or not np.isfinite(parameters).all()
        or np.any(parameters[1] < 0)
    ):
        raise ValueError("Vector parameters have invalid dimensions or values.")
    if clipped_ratio is not None and (
        not math.isfinite(clipped_ratio) or not (0.0 <= clipped_ratio <= 1.0)
    ):
        raise ValueError("clipped_ratio must be a finite number between 0 and 1.")
    connection.execute(
        """INSERT INTO library_vector_parameters(
               singleton, dimensions, model_id, centroid, minima, ranges, clipped_ratio, updated_at
           ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(singleton) DO UPDATE SET dimensions=excluded.dimensions,
               model_id=excluded.model_id, centroid=excluded.centroid,
               minima=excluded.minima, ranges=excluded.ranges,
               clipped_ratio=excluded.clipped_ratio, updated_at=excluded.updated_at""",
        (
            dimensions,
            model_id,
            centroid.tobytes(),
            parameters[0].tobytes(),
            parameters[1].tobytes(),
            clipped_ratio,
            datetime.now(timezone.utc).isoformat(),
        ),
    )


def load_faiss_index(
    connection: sqlite3.Connection, *, empty: bool = False
) -> tuple[Any, dict[int, str]]:
    """Load stored raw codes into IVF1/SQ8 without decoding or re-encoding."""
    params = connection.execute(
        """SELECT dimensions, centroid, minima, ranges
           FROM library_vector_parameters WHERE singleton=1"""
    ).fetchone()
    if params is None:
        raise ValueError("Vector parameters are missing.")
    dimensions = int(params[0])
    centroid = np.frombuffer(params[1], dtype=np.float32).copy()
    minima = np.frombuffer(params[2], dtype=np.float32).copy()
    ranges = np.frombuffer(params[3], dtype=np.float32).copy()
    if (
        dimensions <= 0
        or any(array.shape != (dimensions,) for array in (centroid, minima, ranges))
        or any(not np.isfinite(array).all() for array in (centroid, minima, ranges))
        or np.any(ranges < 0)
    ):
        raise ValueError("Vector parameters have invalid dimensions.")
    quantizer = faiss.IndexFlatIP(dimensions)
    quantizer.add(centroid.reshape(1, dimensions))
    index = faiss.IndexIVFScalarQuantizer(
        quantizer,
        dimensions,
        1,
        faiss.ScalarQuantizer.QT_8bit,
        faiss.METRIC_INNER_PRODUCT,
        True,
    )
    trained = np.concatenate((minima, ranges)).astype(np.float32, copy=False)
    faiss.copy_array_to_vector(trained, index.sq.trained)
    index.is_trained = True
    chunk_by_id: dict[int, str] = {}
    if not empty:
        append_faiss_codes(connection, index, chunk_by_id)
    return index, chunk_by_id


def read_faiss_codes(
    connection: sqlite3.Connection,
    dimensions: int,
    row_ids: list[int] | None = None,
) -> tuple[np.ndarray, np.ndarray, list[tuple[int, str]]]:
    """Read and validate durable SQ8 codes from SQLite without touching a FAISS index."""
    restriction = "" if row_ids is None else "AND v.row_id IN (SELECT value FROM json_each(?))"
    rows = connection.execute(
        f"""SELECT v.row_id, v.chunk_id, v.content_fingerprint, v.code, p.content
           FROM library_vectors AS v
           JOIN library_passages AS m ON m.row_id=v.row_id AND m.chunk_id=v.chunk_id
           JOIN chunks AS p ON p.id=m.internal_chunk_id
           JOIN library_documents AS d ON d.document_key=m.document_key
           WHERE d.vector_enabled=1 AND m.vector_pending=0
             AND v.content_fingerprint=m.content_fingerprint
             {restriction}
           ORDER BY m.row_id""",
        () if row_ids is None else (json.dumps(row_ids),),
    ).fetchall()
    selected_ids: list[int] = []
    codes: list[bytes] = []
    pairs: list[tuple[int, str]] = []
    import hashlib

    for row_id, chunk_id, vector_fp, code, content in rows:
        current_fp = hashlib.sha256(str(content).encode("utf-8")).hexdigest()
        if current_fp != vector_fp:
            continue
        raw = bytes(code)
        if len(raw) != dimensions:
            raise ValueError("Stored SQ8 code has invalid dimensions.")
        int_id = int(row_id)
        selected_ids.append(int_id)
        codes.append(raw)
        pairs.append((int_id, str(chunk_id)))
    if not codes:
        return (
            np.empty(0, dtype=np.int64),
            np.empty((0, dimensions), dtype=np.uint8),
            [],
        )
    packed = np.frombuffer(b"".join(codes), dtype=np.uint8).reshape(-1, dimensions).copy()
    ids = np.asarray(selected_ids, dtype=np.int64)
    return ids, packed, pairs


def apply_faiss_codes(
    index: Any,
    chunk_by_id: dict[int, str],
    ids: np.ndarray,
    packed: np.ndarray,
    pairs: list[tuple[int, str]],
) -> None:
    """Append pre-validated SQ8 codes to an in-memory FAISS index."""
    if not pairs:
        return
    for row_id, chunk_id in pairs:
        chunk_by_id[row_id] = chunk_id
    index.invlists.add_entries(0, len(ids), faiss.swig_ptr(ids), faiss.swig_ptr(packed))
    index.ntotal += len(ids)


def append_faiss_codes(
    connection: sqlite3.Connection,
    index: Any,
    chunk_by_id: dict[int, str],
    row_ids: list[int] | None = None,
) -> None:
    """Append only selected durable codes, ordered by row id."""
    ids, packed, pairs = read_faiss_codes(connection, index.d, row_ids)
    apply_faiss_codes(index, chunk_by_id, ids, packed, pairs)


def search(
    index: Any, chunk_by_id: dict[int, str], queries: np.ndarray, limit: int
) -> list[list[tuple[str, float]]]:
    """Search a loaded index and translate FAISS ids to stable passage ids."""
    scores, ids = index.search(np.ascontiguousarray(queries, dtype=np.float32), limit)
    return [
        [
            (chunk_by_id[int(row_id)], float(score))
            for score, row_id in zip(row_scores, row_ids)
            if int(row_id) in chunk_by_id
        ]
        for row_scores, row_ids in zip(scores, ids)
    ]
