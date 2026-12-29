"""Tests verifying FAISS SQ8 training and sa_encode parity in persist_backfill."""

from __future__ import annotations

from pathlib import Path

import faiss
import numpy as np
import pytest

from library_search_service.storage.library import LibraryRegistry, content_fingerprint
from library_search_service.storage.vectors import (
    load_faiss_index,
    persist_backfill,
    search,
    store_vector_parameters,
)


def _seed_pending(registry: LibraryRegistry, label: str, documents: list[tuple[str, str]]) -> list:
    store = registry.open(label)
    try:
        with store.transaction() as connection:
            for index, (doc_key, text) in enumerate(documents, start=1):
                row_id = registry.allocate_row_id()
                connection.execute(
                    "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 1)",
                    (doc_key,),
                )
                connection.execute(
                    """INSERT INTO chunks(id, document_key, source_digest, file_name,
                                          locator_kind, content, search_view)
                       VALUES (?, ?, 'source', 'synthetic', 'page', ?, ?)""",
                    (index, doc_key, text, text),
                )
                connection.execute(
                    "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                    (index, text, doc_key),
                )
                connection.execute(
                    """INSERT INTO library_passages
                       (chunk_id, internal_chunk_id, document_key, row_id,
                        content_fingerprint, vector_pending)
                       VALUES (?, ?, ?, ?, ?, 1)""",
                    (doc_key, index, doc_key, row_id, content_fingerprint(text)),
                )
        return store.list_pending_passages()
    finally:
        store.close()


def _read_params(
    registry: LibraryRegistry, label: str
) -> tuple[int, np.ndarray, np.ndarray, np.ndarray]:
    store = registry.open(label, create=False, read_only=True)
    try:
        row = store.connection.execute(
            "SELECT dimensions, centroid, minima, ranges "
            "FROM library_vector_parameters WHERE singleton=1"
        ).fetchone()
        assert row is not None
        return (
            int(row[0]),
            np.frombuffer(row[1], dtype=np.float32).copy(),
            np.frombuffer(row[2], dtype=np.float32).copy(),
            np.frombuffer(row[3], dtype=np.float32).copy(),
        )
    finally:
        store.close()


def _read_codes(registry: LibraryRegistry, label: str) -> dict[str, bytes]:
    store = registry.open(label, create=False, read_only=True)
    try:
        return {
            str(row[0]): bytes(row[1])
            for row in store.connection.execute("SELECT chunk_id, code FROM library_vectors")
        }
    finally:
        store.close()


def _reference_ivf_sq8(vectors: np.ndarray) -> tuple[object, np.ndarray, np.ndarray, np.ndarray]:
    dimensions = vectors.shape[1]
    quantizer = faiss.IndexFlatIP(dimensions)
    index = faiss.IndexIVFScalarQuantizer(
        quantizer,
        dimensions,
        1,
        faiss.ScalarQuantizer.QT_8bit,
        faiss.METRIC_INNER_PRODUCT,
        True,
    )
    index.train(vectors)
    centroid = quantizer.reconstruct(0).copy()
    trained = faiss.vector_to_array(index.sq.trained).copy()
    return index, centroid, trained[:dimensions].copy(), trained[dimensions:].copy()


def test_persist_backfill_matches_faiss_sa_encode_and_scores_with_zero_range_dim(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    rng = np.random.default_rng(7)
    vectors = rng.uniform(-1.0, 1.0, size=(24, 6)).astype(np.float32)
    vectors[:, 0] = 0.7  # Constant dimension yields vdiff == 0 in FAISS.
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    documents = [(f"doc-{idx}", f"passage {idx}") for idx in range(len(vectors))]
    pending = _seed_pending(registry, "fresh", documents)

    ref_index, ref_centroid, ref_minima, ref_ranges = _reference_ivf_sq8(vectors)
    # Confirm manual rint actually disagrees on this fixture so the test guards FAISS parity.
    rint_codes = np.clip(
        np.rint(
            (vectors - ref_centroid - ref_minima) / np.where(ref_ranges == 0, 1.0, ref_ranges) * 255
        ),
        0,
        255,
    ).astype(np.uint8)
    ref_codes = ref_index.sa_encode(vectors)
    assert not np.array_equal(rint_codes, ref_codes)

    persist_backfill(registry, "fresh", pending, vectors, "synthetic-model")

    dims, centroid, minima, ranges = _read_params(registry, "fresh")
    assert dims == 6
    assert np.array_equal(centroid, ref_centroid)
    assert np.array_equal(minima, ref_minima)
    assert np.array_equal(ranges, ref_ranges)

    stored_codes = _read_codes(registry, "fresh")
    for row, expected_code in zip(pending, ref_codes):
        assert stored_codes[row.chunk_id] == expected_code.tobytes()

    # Verify loaded index yields identical search scores and ids to direct add_with_ids.
    ref_ids = np.arange(1, len(vectors) + 1, dtype=np.int64)
    ref_index.add_with_ids(vectors, ref_ids)
    query = vectors[:2]
    ref_scores, ref_hits = ref_index.search(query, 5)

    store = registry.open("fresh", create=False, read_only=True)
    try:
        loaded_index, chunk_by_id = load_faiss_index(store.connection)
        loaded_results = search(loaded_index, chunk_by_id, query, 5)
    finally:
        store.close()

    for row_idx in range(len(query)):
        expected_pairs = [
            (pending[int(hit_id) - 1].chunk_id, float(score))
            for score, hit_id in zip(ref_scores[row_idx], ref_hits[row_idx])
        ]
        assert loaded_results[row_idx] == expected_pairs


def test_new_library_training_uses_all_pending_vectors_not_only_first(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    # Place the extreme values in the last vectors so first-vector training differs.
    vectors = np.array(
        [
            [0.5, 0.5, 0.5, 0.5],
            [0.5, 0.5, 0.5, 0.5],
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )
    documents = [(f"p-{idx}", f"text {idx}") for idx in range(len(vectors))]
    pending = _seed_pending(registry, "multi", documents)

    ref_index, ref_centroid, ref_minima, ref_ranges = _reference_ivf_sq8(vectors)
    persist_backfill(registry, "multi", pending, vectors, "synthetic-model")

    _dims, centroid, minima, ranges = _read_params(registry, "multi")
    assert np.array_equal(centroid, ref_centroid)
    assert np.array_equal(minima, ref_minima)
    assert np.array_equal(ranges, ref_ranges)
    assert np.any(ranges > 0)
    # Every stored code must match FAISS encoding from the full training set.
    stored_codes = _read_codes(registry, "multi")
    for row, expected_code in zip(pending, ref_index.sa_encode(vectors)):
        assert stored_codes[row.chunk_id] == expected_code.tobytes()


def test_incremental_backfill_preserves_existing_parameters_and_uses_sa_encode(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    dimensions = 4
    initial_centroid = np.array([0.2, 0.3, 0.1, 0.4], dtype=np.float32)
    initial_minima = np.array([-0.5, -0.4, -0.3, 0.0], dtype=np.float32)
    initial_ranges = np.array([1.2, 1.1, 0.9, 0.0], dtype=np.float32)

    pending = _seed_pending(registry, "existing", [("inc-1", "first"), ("inc-2", "second")])
    store = registry.open("existing")
    try:
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                dimensions,
                "existing-model",
                initial_centroid,
                np.vstack((initial_minima, initial_ranges)),
            )
    finally:
        store.close()

    new_vectors = np.array(
        [
            [0.3, 0.7, 0.2, 0.9],
            [-0.1, 0.1, 0.6, 0.1],
        ],
        dtype=np.float32,
    )
    persist_backfill(registry, "existing", pending, new_vectors, "existing-model")

    dims, centroid, minima, ranges = _read_params(registry, "existing")
    assert dims == dimensions
    assert np.array_equal(centroid, initial_centroid)
    assert np.array_equal(minima, initial_minima)
    assert np.array_equal(ranges, initial_ranges)

    quantizer = faiss.IndexFlatIP(dimensions)
    quantizer.add(initial_centroid.reshape(1, dimensions))
    ref_index = faiss.IndexIVFScalarQuantizer(
        quantizer,
        dimensions,
        1,
        faiss.ScalarQuantizer.QT_8bit,
        faiss.METRIC_INNER_PRODUCT,
        True,
    )
    faiss.copy_array_to_vector(
        np.concatenate((initial_minima, initial_ranges)), ref_index.sq.trained
    )
    ref_index.is_trained = True

    stored_codes = _read_codes(registry, "existing")
    for row, expected_code in zip(pending, ref_index.sa_encode(new_vectors)):
        assert stored_codes[row.chunk_id] == expected_code.tobytes()


def test_persist_backfill_handles_empty_pending_and_bad_dimensions(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    pending = _seed_pending(registry, "invalid", [("bad-1", "text")])
    # Empty pending is a no-op and does not create parameters.
    persist_backfill(registry, "invalid", [], np.empty((0, 4), dtype=np.float32), "synthetic")
    store = registry.open("invalid", create=False, read_only=True)
    try:
        assert (
            store.connection.execute("SELECT count(*) FROM library_vector_parameters").fetchone()[0]
            == 0
        )
    finally:
        store.close()

    with pytest.raises(ValueError, match="Embedding dimensions"):
        persist_backfill(
            registry, "invalid", pending, np.empty((0, 4), dtype=np.float32), "synthetic"
        )
    with pytest.raises(ValueError, match="Embedding dimensions"):
        persist_backfill(
            registry, "invalid", pending, np.ones((1, 0), dtype=np.float32), "synthetic"
        )

    store = registry.open("invalid")
    try:
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                4,
                "synthetic",
                np.zeros(4, dtype=np.float32),
                np.array([[0, 0, 0, 0], [1, 1, 1, 1]], dtype=np.float32),
            )
    finally:
        store.close()

    with pytest.raises(ValueError, match="Embedding dimensions"):
        persist_backfill(
            registry, "invalid", pending, np.ones((1, 3), dtype=np.float32), "synthetic"
        )
