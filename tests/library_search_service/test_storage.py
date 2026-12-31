"""Behavior tests for persistent library storage and raw SQ8 reconstruction."""

from __future__ import annotations

from contextlib import closing
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import sqlite3
import sys

import numpy as np
import pytest

from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import (
    FULLTEXT_DATABASE,
    LibraryRegistry,
    OperationConflict,
    _recover_move_targets,
    content_fingerprint,
    deterministic_import_id,
    move_document,
    read_migration_id_map,
    record_migration_id_map,
)
from library_search_service.storage.vectors import (
    load_faiss_index,
    search,
    store_vector_parameters,
)
from scripts.migrate import import_library_vectors as importer
from scripts.migrate.import_library_vectors import (
    _apply_import_id_plan,
    import_library,
    import_vectors,
    relocate_library,
)
from scripts.migrate.import_library_vectors import (
    main as import_main,
)


def test_registry_delete_removes_external_store_and_catalog_rows(tmp_path: Path) -> None:
    external = tmp_path / "external" / "library.sqlite3"
    external.parent.mkdir()
    registry = LibraryRegistry(tmp_path, {"registered": external})
    store = registry.open("registered")
    store.close()
    catalog = tmp_path / "service-row-ids.sqlite3"
    connection = sqlite3.connect(catalog)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS move_targets "
            "(source_path TEXT NOT NULL, target_path TEXT PRIMARY KEY)"
        )
        connection.commit()
    finally:
        connection.close()

    assert registry.delete("registered") == (True, 0)
    assert not external.exists()
    connection = sqlite3.connect(catalog)
    try:
        assert (
            connection.execute(
                "SELECT 1 FROM library_locations WHERE label='registered'"
            ).fetchone()
            is None
        )
        assert (
            connection.execute(
                "SELECT 1 FROM move_targets WHERE source_path=? OR target_path=?",
                (str(external), str(external)),
            ).fetchone()
            is None
        )
    finally:
        connection.close()
    assert registry.delete("registered") == (False, 0)


def test_missing_vector_index_search_is_empty(tmp_path: Path) -> None:
    manager = VectorIndexManager(LibraryRegistry(tmp_path))
    assert manager.search("missing", np.zeros((1, 2), dtype=np.float32), 10) == [[]]


def test_registry_delete_rejects_invalid_label(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid library label"):
        LibraryRegistry(tmp_path).delete("../outside")


def _legacy_fingerprint(database: Path) -> str:
    connection = sqlite3.connect(database)
    try:
        records = connection.execute(
            "SELECT id, document_key, source_digest, page_index, section, locator_kind, content "
            "FROM chunks ORDER BY id"
        )
        payload = b"".join(json.dumps(list(row)).encode() + b"\n" for row in records)
        return hashlib.sha256(payload).hexdigest()
    finally:
        connection.close()


def _fulltext_dump(database: Path) -> str:
    connection = sqlite3.connect(database)
    try:
        return "\n".join(line for line in connection.iterdump() if "library_" not in line)
    finally:
        connection.close()


def _single_export(root: Path) -> tuple[Path, LibraryRegistry]:
    version = root / "published"
    version.mkdir()
    registry = LibraryRegistry(root, {"library": version / FULLTEXT_DATABASE})
    add_passage(root, "library", "doc-a", "synthetic original", registry=registry)
    manifest = {
        "format": 2,
        "quantizer": "QT_8bit",
        "by_residual": True,
        "dimensions": 3,
        "count": 1,
        "model": "synthetic-model",
        "fingerprint": _legacy_fingerprint(version / FULLTEXT_DATABASE),
    }
    for key, array in {
        "codes": np.asarray([[7, 8, 9]], dtype=np.uint8),
        "ids": np.asarray([1], dtype=np.int64),
        "parameters": np.asarray([[0, 0, 0], [1, 1, 1]], dtype=np.float32),
        "centroid": np.zeros(3, dtype=np.float32),
    }.items():
        manifest[key] = key + ".npy"
        np.save(version / manifest[key], array, allow_pickle=False)
    (version / "bge_m3.numpy.manifest.json").write_text(json.dumps(manifest))
    return version, registry


def _legacy_export_with_two_documents(
    root: Path, exported_ids: list[int]
) -> tuple[Path, LibraryRegistry]:
    version, registry = _single_export(root)
    add_passage(root, "library", "doc-b", "synthetic second document", registry=registry)
    database = version / FULLTEXT_DATABASE
    manifest_path = version / "bge_m3.numpy.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["fingerprint"] = _legacy_fingerprint(database)
    manifest["count"] = len(exported_ids)
    np.save(
        version / manifest["ids"],
        np.asarray(exported_ids, dtype=np.int64),
        allow_pickle=False,
    )
    np.save(
        version / manifest["codes"],
        np.ones((len(exported_ids), manifest["dimensions"]), dtype=np.uint8),
        allow_pickle=False,
    )
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    store = registry.open("library")
    store.close()
    with sqlite3.connect(database) as connection:
        for table in (
            "library_vectors",
            "library_vector_parameters",
            "library_passages",
            "library_documents",
        ):
            connection.execute(f"DROP TABLE {table}")
    return version, registry


def add_passage(
    root: Path,
    label: str,
    document: str,
    text: str,
    *,
    enabled: bool = True,
    registry: LibraryRegistry | None = None,
) -> str:
    selected_registry = registry or LibraryRegistry(root)
    store = selected_registry.open(label)
    chunk_id = f"stable-{document}"
    internal_id = int(
        store.connection.execute("SELECT coalesce(max(id), 0) + 1 FROM chunks").fetchone()[0]
    )
    row_id = selected_registry.allocate_row_id()
    fingerprint = content_fingerprint(text)
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES (?, ?)", (document, int(enabled)))
        connection.execute(
            """INSERT INTO chunks(id, document_key, source_digest, file_name, locator_kind,
                                  content, search_view) VALUES (?, ?, 'source', 'synthetic',
                                  'page', ?, ?)""",
            (internal_id, document, text, text),
        )
        connection.execute(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
            (internal_id, text, document),
        )
        connection.execute(
            """INSERT INTO library_passages
               (chunk_id, internal_chunk_id, document_key, row_id, content_fingerprint,
                vector_pending)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (chunk_id, internal_id, document, row_id, fingerprint, int(enabled)),
        )
    store.close()
    return chunk_id


def test_faiss_load_uses_raw_codes_and_filters_changed_passage(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    chunk_id = add_passage(tmp_path, "shared", "doc-a", "current content")
    store = registry.open("shared")
    passage = store.connection.execute(
        "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?", (chunk_id,)
    ).fetchone()
    raw = np.asarray([[0, 30, 255]], dtype=np.uint8)
    params = np.asarray([[0.0, -1.0, 0.0], [1.0, 2.0, 1.0]], dtype=np.float32)
    with store.transaction() as connection:
        store_vector_parameters(connection, 3, "synthetic-model", np.zeros(3, np.float32), params)
        connection.execute(
            "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
            (passage[0], chunk_id, passage[1], raw.tobytes()),
        )
        connection.execute(
            "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?", (chunk_id,)
        )
    index, identities = load_faiss_index(store.connection)
    assert index.ntotal == 1
    assert identities == {int(passage[0]): chunk_id}
    import faiss

    assert faiss.rev_swig_ptr(index.invlists.get_codes(0), 3).copy().tobytes() == raw.tobytes()
    assert (
        search(index, identities, np.asarray([[0, 1, 0]], dtype=np.float32), 1)[0][0][0] == chunk_id
    )
    with store.transaction() as connection:
        connection.execute("UPDATE chunks SET content='reused id has different content'")
    filtered, filtered_ids = load_faiss_index(store.connection)
    assert filtered.ntotal == 0
    assert filtered_ids == {}
    store.close()


def _snapshot(
    root: Path, label: str, document: str
) -> tuple[list[tuple], list[tuple], list[tuple], list[tuple], list[tuple], tuple | None]:
    store = LibraryRegistry(root).open(label, create=False)
    try:
        return (
            [
                tuple(row)
                for row in store.connection.execute(
                    "SELECT document_key, vector_enabled FROM library_documents WHERE document_key=?",
                    (document,),
                )
            ],
            [
                tuple(row)
                for row in store.connection.execute(
                    """SELECT m.chunk_id, m.row_id, c.document_key, c.source_digest,
                              c.file_name, c.page_index, c.page, c.page_label, c.section,
                              c.locator_kind, c.content, c.search_view, c.block_ids,
                              c.page_source, c.alignment_score, c.alignment_method,
                              m.vector_pending, c.reference_text
                       FROM library_passages AS m
                       JOIN chunks AS c ON c.id=m.internal_chunk_id WHERE m.document_key=?""",
                    (document,),
                )
            ],
            [
                tuple(row)
                for row in store.connection.execute(
                    "SELECT search_text, document_key FROM chunks_fts WHERE document_key=?",
                    (document,),
                )
            ],
            [
                tuple(row)
                for row in store.connection.execute(
                    "SELECT row_id, chunk_id, content_fingerprint, code "
                    "FROM library_vectors ORDER BY row_id"
                )
            ],
            [
                tuple(row)
                for table in ("visual_blocks", "visual_extras", "visual_labels")
                for row in store.connection.execute(
                    f"SELECT * FROM {table} WHERE document_key=? ORDER BY 1", (document,)
                )
            ],
            (
                tuple(
                    store.connection.execute(
                        "SELECT dimensions, model_id, centroid, minima, ranges "
                        "FROM library_vector_parameters WHERE singleton=1"
                    ).fetchone()
                )
                if store.connection.execute(
                    "SELECT 1 FROM library_vector_parameters WHERE singleton=1"
                ).fetchone()
                else None
            ),
        )
    finally:
        store.close()


def _add_movable_vector_and_visuals(root: Path, label: str, chunk_id: str) -> None:
    store = LibraryRegistry(root).open(label)
    passage = store.connection.execute(
        "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?", (chunk_id,)
    ).fetchone()
    with store.transaction() as connection:
        store_vector_parameters(
            connection,
            3,
            "synthetic-model",
            np.zeros(3, dtype=np.float32),
            np.asarray([[0, 0, 0], [1, 1, 1]], dtype=np.float32),
        )
        connection.execute(
            "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
            (passage[0], chunk_id, passage[1], bytes((7, 8, 9))),
        )
        connection.execute(
            "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?", (chunk_id,)
        )
        connection.execute(
            """INSERT INTO visual_blocks
               (asset_id, document_key, source_digest, parser_signature, file_name, block_id,
                block_order, kind, page_index, page, caption, page_context, bbox_json,
                figure_label_display, image_sha256, mime_type, size)
               VALUES ('asset-a', 'doc-a', 'source', 'parser', 'synthetic', 'block-a', 0,
                       'image', 0, 1, 'synthetic caption', 'synthetic context', NULL, 'Figure 1',
                       'digest', 'image/png', 3)"""
        )
        connection.execute(
            """INSERT INTO visual_extras(asset_id, document_key, bound_caption)
               VALUES ('asset-a', 'doc-a', 'synthetic bound caption')"""
        )
        connection.execute(
            """INSERT INTO visual_labels
               (document_key, source_digest, asset_id, block_id, kind, label_key,
                label_display, occurrence)
               VALUES ('doc-a', 'source', 'asset-a', 'block-a', 'figure', '1', 'Figure 1', 0)"""
        )
    store.close()


def _vectors(root: Path, label: str) -> tuple[list[tuple], tuple | None]:
    store = LibraryRegistry(root).open(label, create=False)
    try:
        rows = [
            tuple(row)
            for row in store.connection.execute(
                "SELECT row_id, chunk_id, content_fingerprint, code "
                "FROM library_vectors ORDER BY row_id"
            )
        ]
        params = store.connection.execute(
            "SELECT dimensions, model_id, centroid, minima, ranges "
            "FROM library_vector_parameters WHERE singleton=1"
        ).fetchone()
        return rows, tuple(params) if params is not None else None
    finally:
        store.close()


@pytest.mark.parametrize(
    "failed_stage",
    (
        "before_target_create",
        "target_created",
        "read_source",
        "copy_document",
        "copy_passages",
        "copy_visuals",
        "copy_vectors_and_settings",
        "delete_source",
        "before_commit",
    ),
)
def test_cross_library_move_rolls_back_every_stage(tmp_path: Path, failed_stage: str) -> None:
    add_passage(tmp_path, "origin", "doc-a", "synthetic passage")
    _add_movable_vector_and_visuals(tmp_path, "origin", "stable-doc-a")
    expected = _snapshot(tmp_path, "origin", "doc-a")

    def fail(stage: str) -> None:
        if stage == failed_stage:
            raise RuntimeError(stage)

    with pytest.raises(RuntimeError, match=failed_stage):
        move_document(LibraryRegistry(tmp_path), "origin", "destination", "doc-a", stage_hook=fail)
    assert _snapshot(tmp_path, "origin", "doc-a") == expected
    assert "destination" not in LibraryRegistry(tmp_path).labels()
    assert not (tmp_path / "destination.sqlite3").exists()


def test_cross_library_move_commits_document_passages_and_fts_once(tmp_path: Path) -> None:
    add_passage(tmp_path, "origin", "doc-a", "synthetic passage")
    _add_movable_vector_and_visuals(tmp_path, "origin", "stable-doc-a")
    source_before = _snapshot(tmp_path, "origin", "doc-a")
    count = move_document(LibraryRegistry(tmp_path), "origin", "destination", "doc-a")
    assert count == 1
    assert _snapshot(tmp_path, "origin", "doc-a") == ([], [], [], [], [], source_before[-1])
    assert _snapshot(tmp_path, "destination", "doc-a") == source_before


def test_failed_move_keeps_a_preexisting_empty_target(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    add_passage(tmp_path, "origin", "doc-a", "synthetic")
    registry.open("destination").close()

    def fail(stage: str) -> None:
        if stage == "before_commit":
            raise RuntimeError("synthetic failure")

    with pytest.raises(RuntimeError, match="synthetic failure"):
        move_document(registry, "origin", "destination", "doc-a", stage_hook=fail)
    assert "destination" in LibraryRegistry(tmp_path).labels()
    assert _snapshot(tmp_path, "destination", "doc-a") == ([], [], [], [], [], None)
    assert _snapshot(tmp_path, "origin", "doc-a")[0] == [("doc-a", 1)]


def test_move_keeps_disabled_setting_and_exact_fts_with_occupied_target(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    add_passage(tmp_path, "origin", "doc-a", "original body", enabled=False)
    add_passage(tmp_path, "destination", "doc-b", "unrelated target")
    source = registry.open("origin")
    with source.transaction() as connection:
        connection.execute("UPDATE chunks SET search_view='a different search view'")
        connection.execute("UPDATE chunks_fts SET search_text='original tokenized terms'")
    source.close()
    before = _snapshot(tmp_path, "origin", "doc-a")
    target_before = _snapshot(tmp_path, "destination", "doc-b")
    assert move_document(registry, "origin", "destination", "doc-a") == 1
    assert _snapshot(tmp_path, "destination", "doc-a") == before
    assert _snapshot(tmp_path, "destination", "doc-b") == target_before
    store = registry.open("destination")
    assert (
        store.connection.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'tokenized'"
        ).fetchone()[0]
        == 2
    )
    store.close()


def test_move_with_incompatible_quantizers_commits_pending_keyword_document(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    source_id = add_passage(tmp_path, "origin", "doc-a", "source passage")
    target_id = add_passage(tmp_path, "destination", "doc-b", "target passage")
    for label, chunk_id, offset in (
        ("origin", source_id, 0.0),
        ("destination", target_id, 0.25),
    ):
        store = registry.open(label)
        row = store.connection.execute(
            "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?",
            (chunk_id,),
        ).fetchone()
        parameters = np.asarray(
            [[offset, 0, 0], [1, 1, 1]],
            dtype=np.float32,
        )
        with store.transaction() as connection:
            store_vector_parameters(
                connection, 3, f"model-{label}", np.zeros(3, dtype=np.float32), parameters
            )
            connection.execute(
                "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
                (row[0], chunk_id, row[1], bytes((1, 2, 3))),
            )
            connection.execute(
                "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?", (chunk_id,)
            )
        store.close()
    target_vectors = _vectors(tmp_path, "destination")
    assert move_document(registry, "origin", "destination", "doc-a") == 1
    store = registry.open("destination", read_only=True)
    assert store.list_pending_passages()[0].chunk_id == source_id
    store.close()
    assert _snapshot(tmp_path, "origin", "doc-a")[0] == []
    moved = _snapshot(tmp_path, "destination", "doc-a")
    assert moved[0] == [("doc-a", 1)]
    assert moved[1][0][0] == source_id
    assert _vectors(tmp_path, "destination") == target_vectors
    assert _vectors(tmp_path, "origin")[0] == []
    store = registry.open("destination")
    loaded, identities = load_faiss_index(store.connection)
    assert loaded.ntotal == 1
    assert source_id not in identities.values()
    assert (
        store.connection.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'source'"
        ).fetchone()
        is not None
    )
    store.close()
    manager = VectorIndexManager(registry)
    manager.load_all()
    status = manager.statuses(["destination"])[0]
    assert (status.vector_state, status.vector_documents_backfilling) == ("backfilling", 1)


def test_same_quantizer_move_preserves_source_codes_byte_for_byte(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    source_id = add_passage(tmp_path, "origin", "doc-a", "source passage")
    target_id = add_passage(tmp_path, "destination", "doc-b", "target passage")
    parameters = np.asarray([[0.0, 0, 0], [1, 1, 1]], dtype=np.float32)
    for label, chunk_id, code in (
        ("origin", source_id, bytes((7, 8, 9))),
        ("destination", target_id, bytes((4, 5, 6))),
    ):
        store = registry.open(label)
        row = store.connection.execute(
            "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?",
            (chunk_id,),
        ).fetchone()
        with store.transaction() as connection:
            store_vector_parameters(
                connection, 3, "synthetic-model", np.zeros(3, dtype=np.float32), parameters
            )
            connection.execute(
                "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
                (row[0], chunk_id, row[1], code),
            )
            connection.execute(
                "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?", (chunk_id,)
            )
        store.close()
    source_code = {row[1]: row[3] for row in _vectors(tmp_path, "origin")[0]}[source_id]
    assert move_document(registry, "origin", "destination", "doc-a") == 1
    target_codes = {row[1]: row[3] for row in _vectors(tmp_path, "destination")[0]}
    assert target_codes[source_id] == source_code


def test_pending_passage_backfill_completes_and_becomes_vector_recallable(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    source_id = add_passage(tmp_path, "origin", "doc-a", "source passage")
    target_id = add_passage(tmp_path, "destination", "doc-b", "target passage")
    for label, chunk_id, offset in (
        ("origin", source_id, 0.0),
        ("destination", target_id, 0.25),
    ):
        store = registry.open(label)
        passage = store.connection.execute(
            "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?",
            (chunk_id,),
        ).fetchone()
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                3,
                f"model-{label}",
                np.zeros(3, dtype=np.float32),
                np.asarray([[offset, 0, 0], [1, 1, 1]], dtype=np.float32),
            )
            connection.execute(
                "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
                (passage[0], chunk_id, passage[1], bytes((1, 2, 3))),
            )
            connection.execute(
                "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?", (chunk_id,)
            )
        store.close()
    assert move_document(registry, "origin", "destination", "doc-a") == 1

    store = registry.open("destination")
    pending = store.list_pending_passages()
    assert [(item.chunk_id, item.content) for item in pending] == [(source_id, "source passage")]
    store.write_passage_code(source_id, pending[0].content_fingerprint, bytes((9, 8, 7)))
    assert [item.chunk_id for item in store.list_pending_passages()] == [source_id]
    store.clear_passage_pending(source_id, pending[0].content_fingerprint)
    assert store.list_pending_passages() == []
    index, identities = load_faiss_index(store.connection)
    assert source_id in identities.values()
    assert source_id in {
        chunk_id
        for chunk_id, _score in search(
            index, identities, np.asarray([[0, 1, 0]], dtype=np.float32), 10
        )[0]
    }
    store.close()
    manager = VectorIndexManager(registry)
    manager.load_all()
    status = manager.statuses(["destination"])[0]
    assert (status.vector_state, status.vector_documents_complete) == ("ready", 2)
    assert status.vector_documents_backfilling == 0


def test_pending_backfill_refuses_a_passage_changed_after_listing(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    chunk_id = add_passage(tmp_path, "library", "doc-a", "original passage")
    store = registry.open("library")
    with store.transaction() as connection:
        store_vector_parameters(
            connection,
            2,
            "synthetic-model",
            np.zeros(2, dtype=np.float32),
            np.asarray([[0, 0], [1, 1]], dtype=np.float32),
        )
        connection.execute("UPDATE chunks SET content='changed passage'")
    pending = store.list_pending_passages()
    assert pending[0].chunk_id == chunk_id
    with pytest.raises(OperationConflict, match="changed during vector backfill"):
        store.write_passage_code(chunk_id, pending[0].content_fingerprint, bytes((5, 6)))
    assert (
        store.connection.execute(
            "SELECT count(*) FROM library_vectors WHERE chunk_id=?", (chunk_id,)
        ).fetchone()[0]
        == 0
    )
    store.close()


def test_backfill_refuses_missing_disabled_or_completed_passages(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    enabled_id = add_passage(tmp_path, "library", "enabled", "enabled passage")
    disabled_id = add_passage(tmp_path, "library", "disabled", "disabled passage", enabled=False)
    store = registry.open("library")
    with store.transaction() as connection:
        store_vector_parameters(
            connection,
            2,
            "synthetic-model",
            np.zeros(2, dtype=np.float32),
            np.asarray([[0, 0], [1, 1]], dtype=np.float32),
        )
    pending = {item.chunk_id: item for item in store.list_pending_passages()}
    with pytest.raises(OperationConflict, match="no longer present"):
        store.write_passage_code("missing", content_fingerprint("missing"), bytes((1, 2)))
    with pytest.raises(OperationConflict, match="not pending"):
        store.write_passage_code(
            disabled_id, content_fingerprint("disabled passage"), bytes((1, 2))
        )
    with pytest.raises(ValueError, match="stored vector dimensions"):
        store.write_passage_code(
            enabled_id, pending[enabled_id].content_fingerprint, bytes((1, 2, 3))
        )
    with pytest.raises(ValueError, match="stored vector dimensions"):
        store.write_passage_code(enabled_id, pending[enabled_id].content_fingerprint, bytes((1,)))
    store.connection.execute("DELETE FROM library_vector_parameters")
    with pytest.raises(ValueError, match="stored vector dimensions"):
        store.write_passage_code(enabled_id, pending[enabled_id].content_fingerprint, bytes((1, 2)))
    with store.transaction() as connection:
        store_vector_parameters(
            connection,
            2,
            "synthetic-model",
            np.zeros(2, dtype=np.float32),
            np.asarray([[0, 0], [1, 1]], dtype=np.float32),
        )
    store.write_passage_code(enabled_id, pending[enabled_id].content_fingerprint, bytes((1, 2)))
    with pytest.raises(OperationConflict, match="no longer present"):
        store.clear_passage_pending("missing", content_fingerprint("missing"))
    with pytest.raises(OperationConflict, match="changed during vector backfill"):
        store.clear_passage_pending(enabled_id, content_fingerprint("wrong passage"))
    store.clear_passage_pending(enabled_id, pending[enabled_id].content_fingerprint)
    with pytest.raises(OperationConflict, match="not pending"):
        store.write_passage_code(enabled_id, pending[enabled_id].content_fingerprint, bytes((1, 2)))
    with pytest.raises(OperationConflict, match="no longer present"):
        store.clear_passage_pending("missing", content_fingerprint("missing"))
    with pytest.raises(OperationConflict, match="changed during vector backfill"):
        store.clear_passage_pending(enabled_id, content_fingerprint("wrong passage"))
    store.close()


def test_empty_registry_and_migration_id_inputs_have_stable_public_results(
    tmp_path: Path,
) -> None:
    assert LibraryRegistry(tmp_path / "not-created").labels() == []
    assert read_migration_id_map(tmp_path, "library") == {"document": {}, "passage": {}}
    for invalid_label in ("../outside", ""):
        with pytest.raises(ValueError, match="Invalid library label"):
            deterministic_import_id(invalid_label, "document", "legacy-id")
        with pytest.raises(ValueError, match="Invalid library label"):
            read_migration_id_map(tmp_path, invalid_label)
        with pytest.raises(ValueError, match="Invalid library label"):
            record_migration_id_map(tmp_path, invalid_label, [])
    for kind, old_id in (("unknown", "legacy-id"), ("document", "")):
        with pytest.raises(ValueError, match="Invalid migration identifier"):
            deterministic_import_id("library", kind, old_id)


def test_migration_mapping_refuses_non_deterministic_and_conflicting_ids(tmp_path: Path) -> None:
    expected = deterministic_import_id("library", "document", "legacy-id")
    with pytest.raises(ValueError, match="does not match"):
        record_migration_id_map(tmp_path, "library", [("document", "legacy-id", "wrong-id")])
    record_migration_id_map(tmp_path, "library", [("document", "legacy-id", expected)])
    catalog = sqlite3.connect(tmp_path / "service-row-ids.sqlite3")
    catalog.execute(
        "UPDATE library_id_map SET new_id='conflicting-id' WHERE library_label='library'"
    )
    catalog.commit()
    catalog.close()
    with pytest.raises(ValueError, match="already maps"):
        record_migration_id_map(tmp_path, "library", [("document", "legacy-id", expected)])
    assert read_migration_id_map(tmp_path, "library")["document"]["legacy-id"] == "conflicting-id"


def test_migration_id_collision_rolls_back_document_rewrite(tmp_path: Path) -> None:
    store = LibraryRegistry(tmp_path).open("library")
    current_id = "old-document"
    new_id = deterministic_import_id("library", "document", current_id)
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES (?, 1)", (current_id,))
        connection.execute("INSERT INTO library_documents VALUES (?, 0)", (new_id,))
    with pytest.raises(ValueError, match="already belongs to another record"):
        _apply_import_id_plan(store, [(current_id, new_id, 1)], [])
    assert (
        store.connection.execute(
            "SELECT vector_enabled FROM library_documents WHERE document_key=?", (current_id,)
        ).fetchone()[0]
        == 1
    )
    assert (
        store.connection.execute(
            "SELECT vector_enabled FROM library_documents WHERE document_key=?", (new_id,)
        ).fetchone()[0]
        == 0
    )
    store.close()


def test_import_cli_rejects_missing_database_and_direct_entrypoint_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    version, _registry = _single_export(tmp_path)
    missing_version = tmp_path / "missing"
    missing_version.mkdir()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_library_vectors.py",
            "--version-dir",
            str(missing_version),
            "--store-root",
            str(tmp_path / "unused"),
            "--library-id",
            "library",
        ],
    )
    with pytest.raises(SystemExit) as error:
        import_main()
    assert error.value.code == 2
    assert "no full-text database" in capsys.readouterr().err

    repository_root = str(Path(__file__).resolve().parents[2])
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry != repository_root])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_library_vectors.py",
            "--version-dir",
            str(version),
            "--store-root",
            str(tmp_path / "unused-root"),
            "--library-id",
            "library",
            "--dry-run",
        ],
    )
    with pytest.raises(SystemExit) as entrypoint:
        runpy.run_path(
            str(Path(repository_root) / "scripts/migrate/import_library_vectors.py"),
            run_name="__main__",
        )
    assert entrypoint.value.code == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True


def _exit_during_move(root: str, failed_stage: str) -> None:
    def exit_at_stage(stage: str) -> None:
        if stage == failed_stage:
            os._exit(73)

    move_document(
        LibraryRegistry(Path(root)), "origin", "destination", "doc-a", stage_hook=exit_at_stage
    )


@pytest.mark.parametrize(
    "failed_stage",
    (
        "before_target_create",
        "target_created",
        "read_source",
        "copy_document",
        "copy_passages",
        "copy_visuals",
        "copy_vectors_and_settings",
        "delete_source",
        "before_commit",
        "after_commit",
    ),
)
def test_process_exit_during_move_recovers_to_one_complete_side(
    tmp_path: Path, failed_stage: str
) -> None:
    add_passage(tmp_path, "origin", "doc-a", "synthetic passage")
    _add_movable_vector_and_visuals(tmp_path, "origin", "stable-doc-a")
    expected = _snapshot(tmp_path, "origin", "doc-a")
    process = multiprocessing.Process(target=_exit_during_move, args=(str(tmp_path), failed_stage))
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 73
    source = _snapshot(tmp_path, "origin", "doc-a")
    labels = LibraryRegistry(tmp_path).labels()
    target = (
        _snapshot(tmp_path, "destination", "doc-a")
        if "destination" in labels
        else ([], [], [], [], [], None)
    )
    source_empty = ([], [], [], [], [], expected[-1])
    target_empty = ([], [], [], [], [], None)
    assert (source, target) in ((expected, target_empty), (source_empty, expected))
    assert ("destination" in labels) == (failed_stage == "after_commit")


@pytest.mark.parametrize(
    "failed_stage",
    (
        "before_target_create",
        "target_created",
        "read_source",
        "copy_document",
        "copy_passages",
        "copy_visuals",
        "copy_vectors_and_settings",
        "delete_source",
        "before_commit",
        "after_commit",
    ),
)
def test_process_exit_with_incompatible_quantizers_is_atomic_at_each_stage(
    tmp_path: Path, failed_stage: str
) -> None:
    registry = LibraryRegistry(tmp_path)
    source_id = add_passage(tmp_path, "origin", "doc-a", "source passage")
    target_id = add_passage(tmp_path, "destination", "doc-b", "target passage")
    for label, chunk_id, offset in (
        ("origin", source_id, 0.0),
        ("destination", target_id, 0.25),
    ):
        store = registry.open(label)
        passage = store.connection.execute(
            "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?",
            (chunk_id,),
        ).fetchone()
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                3,
                f"model-{label}",
                np.zeros(3, dtype=np.float32),
                np.asarray([[offset, 0, 0], [1, 1, 1]], dtype=np.float32),
            )
            connection.execute(
                "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
                (passage[0], chunk_id, passage[1], bytes((1, 2, 3))),
            )
            connection.execute(
                "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?", (chunk_id,)
            )
        store.close()
    source_before = _snapshot(tmp_path, "origin", "doc-a")
    target_before = _snapshot(tmp_path, "destination", "doc-a")
    target_unrelated_before = _snapshot(tmp_path, "destination", "doc-b")

    process = multiprocessing.Process(target=_exit_during_move, args=(str(tmp_path), failed_stage))
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 73
    source_after = _snapshot(tmp_path, "origin", "doc-a")
    target_after = _snapshot(tmp_path, "destination", "doc-a")
    target_unrelated_after = _snapshot(tmp_path, "destination", "doc-b")
    assert target_unrelated_after == target_unrelated_before
    if failed_stage == "after_commit":
        assert source_after == ([], [], [], [], [], source_before[-1])
        assert target_after[0] == [("doc-a", 1)]
        assert target_after[1][0][0] == source_id
        assert target_after[3] == target_before[3]
        assert target_after[-1] == target_before[-1]
        assert target_after[1][0][-2] == 1
        assert _vectors(tmp_path, "origin")[0] == []
    else:
        assert source_after == source_before
        assert target_after == target_before


def test_process_exit_during_move_preserves_preexisting_empty_target(tmp_path: Path) -> None:
    add_passage(tmp_path, "origin", "doc-a", "synthetic")
    LibraryRegistry(tmp_path).open("destination").close()
    before = _snapshot(tmp_path, "origin", "doc-a")
    process = multiprocessing.Process(
        target=_exit_during_move, args=(str(tmp_path), "before_commit")
    )
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 73
    registry = LibraryRegistry(tmp_path)
    assert registry.labels() == ["destination", "origin"]
    assert _snapshot(tmp_path, "origin", "doc-a") == before
    assert _snapshot(tmp_path, "destination", "doc-a") == ([], [], [], [], [], None)


def test_library_label_is_opaque_and_never_resolved_as_a_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid library label"):
        LibraryRegistry(tmp_path).open("../outside")


def test_recovery_and_move_reject_invalid_or_unopenable_targets(tmp_path: Path) -> None:
    _recover_move_targets(tmp_path)
    registry = LibraryRegistry(tmp_path)
    add_passage(tmp_path, "origin", "doc-a", "synthetic")
    with pytest.raises(ValueError, match="Invalid library label"):
        move_document(registry, "origin", "../invalid", "doc-a")
    invalid_target = tmp_path / "missing-parent" / "destination.sqlite3"
    broken_registry = LibraryRegistry(tmp_path, {"unopenable": invalid_target})
    before = _snapshot(tmp_path, "origin", "doc-a")
    with pytest.raises(sqlite3.OperationalError, match="unable to open database"):
        move_document(broken_registry, "origin", "unopenable", "doc-a")
    assert _snapshot(tmp_path, "origin", "doc-a") == before


def test_storage_uses_rollback_journal_mode(tmp_path: Path) -> None:
    store = LibraryRegistry(tmp_path).open("library")
    assert store.connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 9
    store.close()


def test_startup_finishes_with_corrupt_parameters_reported_per_library(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("broken")
    with store.transaction() as connection:
        connection.execute("INSERT INTO library_documents VALUES ('doc-a', 1)")
        connection.execute(
            """INSERT INTO library_vector_parameters
               (singleton, dimensions, model_id, centroid, minima, ranges)
               VALUES (1, 2, 'synthetic', x'00', x'00', x'00')"""
        )
    store.close()
    manager = VectorIndexManager(registry)
    assert manager.service_state == "loading"
    assert manager.statuses(["broken"])[0].vector_state == "loading"
    manager.load_all()
    assert manager.service_state == "ready"
    status = manager.statuses(["broken"])[0]
    assert status.vector_state == "corrupt"
    assert status.reason_code == "vector_index_corrupt"


def test_startup_continues_loading_other_libraries_after_database_corruption(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    chunk_id = add_passage(tmp_path, "healthy", "doc-a", "synthetic passage")
    store = registry.open("healthy")
    passage = store.connection.execute(
        "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?", (chunk_id,)
    ).fetchone()
    with store.transaction() as connection:
        store_vector_parameters(
            connection,
            3,
            "synthetic-model",
            np.zeros(3, dtype=np.float32),
            np.asarray([[0, 0, 0], [1, 1, 1]], dtype=np.float32),
        )
        connection.execute(
            "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
            (passage[0], chunk_id, passage[1], bytes((1, 2, 3))),
        )
        connection.execute(
            "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?", (chunk_id,)
        )
    store.close()
    (tmp_path / "aaa-corrupt.sqlite3").write_bytes(b"not a SQLite database")

    manager = VectorIndexManager(registry)
    manager.load_all()

    assert manager.service_state == "ready"
    assert manager.get("healthy") is not None
    assert manager.statuses(["healthy"])[0].vector_state == "ready"
    assert manager.statuses(["aaa-corrupt"])[0].reason_code == "vector_index_corrupt"


def test_startup_reports_missing_vector_table_without_stopping_other_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import library_search_service.storage.index_manager as index_manager

    registry = LibraryRegistry(tmp_path)
    add_passage(tmp_path, "broken", "doc-broken", "synthetic")
    add_passage(tmp_path, "healthy", "doc-healthy", "synthetic")
    for label in ("broken", "healthy"):
        store = registry.open(label)
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                1,
                "synthetic-model",
                np.zeros(1, dtype=np.float32),
                np.asarray([[0], [1]], dtype=np.float32),
            )
        store.close()
    original_loader = index_manager.load_faiss_index

    def fail_missing_table(connection: sqlite3.Connection):
        if connection.execute("PRAGMA database_list").fetchone()[2].endswith("broken.sqlite3"):
            raise sqlite3.OperationalError("no such table: library_vectors")
        return original_loader(connection)

    monkeypatch.setattr(index_manager, "load_faiss_index", fail_missing_table)
    manager = VectorIndexManager(registry)
    manager.load_all()
    assert manager.statuses(["broken"])[0].reason_code == "vector_index_missing"
    assert manager.statuses(["healthy"])[0].vector_state == "backfilling"


def test_status_distinguishes_missing_disabled_and_backfilling_libraries(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    add_passage(tmp_path, "disabled", "disabled-doc", "synthetic", enabled=False)
    add_passage(tmp_path, "missing-parameters", "missing-doc", "synthetic")
    add_passage(tmp_path, "backfilling", "pending-doc", "synthetic")
    backfill_store = registry.open("backfilling")
    with backfill_store.transaction() as connection:
        store_vector_parameters(
            connection,
            1,
            "synthetic-model",
            np.zeros(1, dtype=np.float32),
            np.asarray([[0], [1]], dtype=np.float32),
        )
    backfill_store.close()
    manager = VectorIndexManager(registry)
    manager.load_all()

    missing = manager.statuses(["absent"])[0]
    disabled = manager.statuses(["disabled"])[0]
    no_parameters = manager.statuses(["missing-parameters"])[0]
    backfilling = manager.statuses(["backfilling"])[0]

    assert (missing.vector_state, missing.reason_code) == ("missing", "vector_index_missing")
    assert (disabled.vector_state, disabled.reason_code) == ("disabled", "none")
    assert (no_parameters.vector_state, no_parameters.reason_code) == (
        "missing",
        "vector_index_missing",
    )
    assert (backfilling.vector_state, backfilling.reason_code) == (
        "backfilling",
        "vector_index_missing",
    )


def test_empty_export_keeps_keyword_search_without_a_dense_index(tmp_path: Path) -> None:
    version, registry = _single_export(tmp_path)
    manifest_path = version / "bge_m3.numpy.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    dimensions = manifest["dimensions"]
    np.save(version / manifest["codes"], np.empty((0, dimensions), dtype=np.uint8))
    np.save(version / manifest["ids"], np.empty(0, dtype=np.int64))
    manifest["count"] = 0
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = import_vectors(version, registry, "library", dry_run=False)
    assert (result["matched"], result["written"]) == (0, 0)
    manager = VectorIndexManager(registry)
    manager.load_all()
    status = manager.statuses(["library"])[0]
    assert (status.fulltext_available, status.vector_state, status.reason_code) == (
        True,
        "missing",
        "vector_index_missing",
    )
    from library_search_service.storage.fulltext import search_database

    hits = search_database(version / FULLTEXT_DATABASE, "synthetic", top_k=1)
    assert [row["content"] for row in hits] == ["synthetic original"]


def test_legacy_empty_export_disables_every_document(tmp_path: Path) -> None:
    version, registry = _legacy_export_with_two_documents(tmp_path, [])
    result = import_vectors(version, registry, "library", dry_run=False)
    assert (result["matched"], result["written"]) == (0, 0)
    store = registry.open("library")
    rows = store.connection.execute(
        "SELECT document_key, vector_enabled FROM library_documents ORDER BY document_key"
    )
    assert [tuple(row) for row in rows] == [
        (deterministic_import_id("library", "document", "doc-a"), 0),
        (deterministic_import_id("library", "document", "doc-b"), 0),
    ]
    store.close()


def test_legacy_partial_export_enables_only_documents_with_codes(tmp_path: Path) -> None:
    version, registry = _legacy_export_with_two_documents(tmp_path, [1])
    result = import_vectors(version, registry, "library", dry_run=False)
    assert (result["matched"], result["written"]) == (1, 1)
    store = registry.open("library")
    rows = store.connection.execute(
        "SELECT document_key, vector_enabled FROM library_documents ORDER BY document_key"
    )
    assert [tuple(row) for row in rows] == [
        (deterministic_import_id("library", "document", "doc-a"), 1),
        (deterministic_import_id("library", "document", "doc-b"), 0),
    ]
    store.close()


def test_library_added_after_preload_is_reported_as_missing(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    manager = VectorIndexManager(registry)
    manager.load_all()
    add_passage(tmp_path, "created-later", "doc", "synthetic")
    status = manager.statuses(["created-later"])[0]
    assert (status.vector_state, status.reason_code) == ("missing", "vector_index_missing")


def test_import_dry_run_is_read_only_and_repeat_is_noop(tmp_path: Path) -> None:
    version = tmp_path / "published"
    version.mkdir()
    registry = LibraryRegistry(tmp_path, {"library": version / FULLTEXT_DATABASE})
    chunk_id = add_passage(
        tmp_path,
        "library",
        "doc-a",
        "synthetic indexed text",
        registry=registry,
    )
    store = registry.open("library")
    row = store.connection.execute(
        "SELECT internal_chunk_id FROM library_passages WHERE chunk_id=?", (chunk_id,)
    ).fetchone()
    before = [
        tuple(record)
        for record in store.connection.execute(
            "SELECT id, document_key, content, search_view FROM chunks ORDER BY id"
        )
    ]
    store.close()
    arrays = {
        "codes": np.asarray([[1, 2, 3]], dtype=np.uint8),
        "ids": np.asarray([row[0]], dtype=np.int64),
        "parameters": np.asarray([[0, 0, 0], [1, 1, 1]], dtype=np.float32),
        "centroid": np.zeros(3, dtype=np.float32),
    }
    manifest: dict[str, object] = {
        "format": 2,
        "quantizer": "QT_8bit",
        "by_residual": True,
        "dimensions": 3,
        "count": 1,
        "model": "synthetic-model",
        "fingerprint": _legacy_fingerprint(version / FULLTEXT_DATABASE),
    }
    for key, array in arrays.items():
        filename = f"synthetic.{key}.npy"
        np.save(version / filename, array, allow_pickle=False)
        manifest[key] = filename
    manifest_path = version / "bge_m3.numpy.manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    fulltext_before = _fulltext_dump(version / FULLTEXT_DATABASE)
    database_before = (version / FULLTEXT_DATABASE).read_bytes()
    mapping_before = read_migration_id_map(tmp_path, "library")
    dry = import_vectors(version, registry, "library", dry_run=True)
    assert dry == {
        "matched": 1,
        "written": 0,
        "documents_renumbered": 1,
        "passages_renumbered": 1,
        "dry_run": True,
    }
    assert (version / FULLTEXT_DATABASE).read_bytes() == database_before
    assert read_migration_id_map(tmp_path, "library") == mapping_before
    store = registry.open("library")
    assert store.connection.execute("SELECT count(*) FROM library_vectors").fetchone()[0] == 0
    assert [
        tuple(record)
        for record in store.connection.execute(
            "SELECT id, document_key, content, search_view FROM chunks ORDER BY id"
        )
    ] == before
    store.close()
    first = import_vectors(version, registry, "library", dry_run=False)
    imported_database = (version / FULLTEXT_DATABASE).read_bytes()
    second = import_vectors(version, registry, "library", dry_run=False)
    assert first == {
        "matched": 1,
        "written": 1,
        "documents_renumbered": 1,
        "passages_renumbered": 1,
        "dry_run": False,
    }
    assert second == {
        "matched": 1,
        "written": 0,
        "documents_renumbered": 0,
        "passages_renumbered": 0,
        "dry_run": False,
    }
    assert (version / FULLTEXT_DATABASE).read_bytes() == imported_database
    assert _fulltext_dump(version / FULLTEXT_DATABASE) == fulltext_before
    assert manifest_path.is_file()
    assert all((version / f"synthetic.{key}.npy").is_file() for key in arrays)
    store = registry.open("library")
    new_document_id = deterministic_import_id("library", "document", "doc-a")
    new_chunk_id = deterministic_import_id("library", "passage", "stable-doc-a")
    assert (
        store.connection.execute("SELECT document_key FROM library_documents").fetchone()[0]
        == new_document_id
    )
    assert tuple(
        store.connection.execute("SELECT document_key, chunk_id FROM library_passages").fetchone()
    ) == (new_document_id, new_chunk_id)
    assert read_migration_id_map(tmp_path, "library") == {
        "document": {"doc-a": new_document_id},
        "passage": {"stable-doc-a": new_chunk_id},
    }
    assert (
        store.connection.execute(
            "SELECT code FROM library_vectors WHERE chunk_id=?", (new_chunk_id,)
        ).fetchone()[0]
        == arrays["codes"][0].tobytes()
    )
    store.close()


def test_import_assigns_stable_distinct_ids_per_library_and_records_both_maps(
    tmp_path: Path,
) -> None:
    versions = {label: tmp_path / f"version-{label}" for label in ("alpha", "beta")}
    for version in versions.values():
        version.mkdir()
    registry = LibraryRegistry(
        tmp_path,
        {label: version / FULLTEXT_DATABASE for label, version in versions.items()},
    )
    fulltext_before: dict[str, str] = {}
    for label, version in versions.items():
        add_passage(
            tmp_path,
            label,
            "same-document",
            "synthetic same file",
            registry=registry,
        )
        fulltext_before[label] = _fulltext_dump(version / FULLTEXT_DATABASE)
        manifest: dict[str, object] = {
            "format": 2,
            "quantizer": "QT_8bit",
            "by_residual": True,
            "dimensions": 2,
            "count": 1,
            "model": "synthetic-model",
            "fingerprint": _legacy_fingerprint(version / FULLTEXT_DATABASE),
        }
        arrays = {
            "codes": np.asarray([[3, 4]], dtype=np.uint8),
            "ids": np.asarray([1], dtype=np.int64),
            "parameters": np.asarray([[0, 0], [1, 1]], dtype=np.float32),
            "centroid": np.zeros(2, dtype=np.float32),
        }
        for key, array in arrays.items():
            manifest[key] = f"{key}.npy"
            np.save(version / manifest[key], array, allow_pickle=False)
        (version / "bge_m3.numpy.manifest.json").write_text(json.dumps(manifest))

    observed: dict[str, tuple[str, str]] = {}
    for label, version in versions.items():
        first = import_vectors(version, registry, label, dry_run=False)
        second = import_vectors(version, registry, label, dry_run=False)
        assert first["written"] == 1
        assert second["written"] == 0
        assert second["documents_renumbered"] == 0
        assert second["passages_renumbered"] == 0
        store = registry.open(label)
        document_id = str(
            store.connection.execute("SELECT document_key FROM library_documents").fetchone()[0]
        )
        passage_id = str(
            store.connection.execute("SELECT chunk_id FROM library_passages").fetchone()[0]
        )
        store.close()
        observed[label] = (document_id, passage_id)
        assert _fulltext_dump(version / FULLTEXT_DATABASE) == fulltext_before[label]
        assert read_migration_id_map(tmp_path, label) == {
            "document": {"same-document": document_id},
            "passage": {"stable-same-document": passage_id},
        }

    assert observed["alpha"][0] != observed["beta"][0]
    assert observed["alpha"][1] != observed["beta"][1]
    assert observed == {
        label: (
            deterministic_import_id(label, "document", "same-document"),
            deterministic_import_id(label, "passage", "stable-same-document"),
        )
        for label in versions
    }


def test_import_dry_run_does_not_add_tables_to_legacy_database(tmp_path: Path) -> None:
    version = tmp_path / "legacy-version"
    version.mkdir()
    database = version / FULLTEXT_DATABASE
    connection = sqlite3.connect(database)
    connection.execute(
        """CREATE TABLE chunks(
               id INTEGER PRIMARY KEY, document_key TEXT, source_digest TEXT, file_name TEXT,
               page_index INTEGER, page INTEGER, page_label TEXT, section TEXT,
               locator_kind TEXT, content TEXT, search_view TEXT, block_ids TEXT,
               page_source TEXT, alignment_score REAL, alignment_method TEXT, reference_text TEXT
           )"""
    )
    connection.execute(
        "INSERT INTO chunks VALUES (1, 'doc', 'source', 'name', 0, NULL, NULL, NULL, "
        "'page', 'synthetic', '', '[]', NULL, NULL, NULL, '')"
    )
    connection.commit()
    connection.close()
    arrays = {
        "codes": np.asarray([[4, 5]], dtype=np.uint8),
        "ids": np.asarray([1], dtype=np.int64),
        "parameters": np.asarray([[0, 0], [1, 1]], dtype=np.float32),
        "centroid": np.zeros(2, dtype=np.float32),
    }
    manifest: dict[str, object] = {
        "format": 2,
        "quantizer": "QT_8bit",
        "by_residual": True,
        "dimensions": 2,
        "count": 1,
        "model": "synthetic-model",
        "fingerprint": _legacy_fingerprint(database),
    }
    for key, array in arrays.items():
        filename = f"legacy.{key}.npy"
        np.save(version / filename, array, allow_pickle=False)
        manifest[key] = filename
    (version / "bge_m3.numpy.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    registry = LibraryRegistry(tmp_path, {"library": database})
    result = import_vectors(version, registry, "library", dry_run=True)
    assert result == {
        "matched": 1,
        "written": 0,
        "documents_renumbered": 1,
        "passages_renumbered": 1,
        "dry_run": True,
    }
    connection = sqlite3.connect(database)
    tables = {
        row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "chunks" in tables
    assert not {"library_documents", "library_passages", "library_vectors"}.intersection(tables)
    assert connection.execute("SELECT content FROM chunks WHERE id=1").fetchone()[0] == "synthetic"
    connection.close()


def test_import_dry_run_leaves_pending_move_recovery_untouched(tmp_path: Path) -> None:
    version, _ = _single_export(tmp_path)
    add_passage(tmp_path, "origin", "doc-a", "synthetic move")
    process = multiprocessing.Process(
        target=_exit_during_move, args=(str(tmp_path), "before_commit")
    )
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 73
    before = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    result = import_vectors(version, LibraryRegistry(tmp_path), "library", dry_run=True)
    assert result == {
        "matched": 1,
        "written": 0,
        "documents_renumbered": 1,
        "passages_renumbered": 1,
        "dry_run": True,
    }
    assert {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    } == before
    assert "destination" not in LibraryRegistry(tmp_path).labels()


@pytest.mark.parametrize("dry_run", (True, False))
def test_import_rejects_legacy_export_after_passage_id_reused(
    tmp_path: Path, dry_run: bool
) -> None:
    version, registry = _single_export(tmp_path)
    store = registry.open("library")
    with store.transaction() as connection:
        connection.execute("UPDATE chunks SET content='reused id different text'")
    store.close()
    with pytest.raises(ValueError, match="fingerprint does not match"):
        import_vectors(version, registry, "library", dry_run=dry_run)
    store = registry.open("library")
    assert store.connection.execute("SELECT count(*) FROM library_vectors").fetchone()[0] == 0
    store.close()


def test_imported_location_is_loaded_after_registry_restart(tmp_path: Path) -> None:
    version, registry = _single_export(tmp_path)
    import_vectors(version, registry, "library", dry_run=False)
    manager = VectorIndexManager(LibraryRegistry(tmp_path))
    manager.load_all()
    assert manager.service_state == "ready"
    assert manager.statuses(["library"])[0].vector_state == "ready"
    index, identities = manager.get("library")
    assert search(index, identities, np.ones((1, 3), np.float32), 1)[0][0][0] == (
        deterministic_import_id("library", "passage", "stable-doc-a")
    )


def test_import_cli_dry_run_reports_count_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    version, _ = _single_export(tmp_path)
    database = version / FULLTEXT_DATABASE
    before = database.read_bytes()
    files_before = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "scripts/migrate/import_library_vectors.py",
            "--version-dir",
            str(version),
            "--store-root",
            str(tmp_path / "unused-root"),
            "--library-id",
            "library",
            "--dry-run",
        ],
    )
    assert import_main() == 0
    assert json.loads(capsys.readouterr().out) == {
        "matched": 1,
        "written": 0,
        "documents": 1,
        "passages": 1,
        "duplicates_removed": 0,
        "documents_renumbered": 1,
        "passages_renumbered": 1,
        "copied_bytes": database.stat().st_size,
        "source_logs": [],
        "interrupted_copy": False,
        "dry_run": True,
    }
    assert database.read_bytes() == before
    assert {path.relative_to(tmp_path) for path in tmp_path.rglob("*")} == files_before


def test_import_skips_vector_disabled_documents(tmp_path: Path) -> None:
    version, registry = _single_export(tmp_path)
    store = registry.open("library")
    store.register_document("doc-a", False)
    store.close()
    assert import_vectors(version, registry, "library", dry_run=False) == {
        "matched": 0,
        "written": 0,
        "documents_renumbered": 1,
        "passages_renumbered": 1,
        "dry_run": False,
    }


def test_import_with_no_matching_fingerprint_keeps_library_keyword_only(
    tmp_path: Path,
) -> None:
    version, registry = _single_export(tmp_path)
    store = registry.open("library")
    with store.transaction() as connection:
        connection.execute("UPDATE library_passages SET content_fingerprint='changed-fingerprint'")
    store.close()

    first_result = import_vectors(version, registry, "library", dry_run=False)
    store = registry.open("library")
    assert (
        store.connection.execute("SELECT count(*) FROM library_vector_parameters").fetchone()[0]
        == 0
    )
    assert store.connection.execute("SELECT count(*) FROM library_vectors").fetchone()[0] == 0
    store.close()

    manager = VectorIndexManager(LibraryRegistry(tmp_path))
    manager.load_all()
    status = manager.statuses(["library"])[0]
    assert (status.fulltext_available, status.vector_state, status.reason_code) == (
        True,
        "missing",
        "vector_index_missing",
    )

    second_result = import_vectors(version, registry, "library", dry_run=False)
    assert (first_result["matched"], first_result["written"]) == (0, 0)
    assert (second_result["matched"], second_result["written"]) == (0, 0)
    store = registry.open("library")
    assert (
        store.connection.execute("SELECT count(*) FROM library_vector_parameters").fetchone()[0]
        == 0
    )
    store.close()


def test_repeat_import_rejects_different_codes_or_parameters(tmp_path: Path) -> None:
    version, registry = _single_export(tmp_path)
    import_vectors(version, registry, "library", dry_run=False)
    np.save(version / "codes.npy", np.asarray([[10, 8, 9]], np.uint8), allow_pickle=False)
    with pytest.raises(ValueError, match="different vector rows"):
        import_vectors(version, registry, "library", dry_run=False)
    np.save(version / "codes.npy", np.asarray([[7, 8, 9]], np.uint8), allow_pickle=False)
    np.save(version / "centroid.npy", np.ones(3, np.float32), allow_pickle=False)
    with pytest.raises(ValueError, match="different vector parameters"):
        import_vectors(version, registry, "library", dry_run=False)
    assert _vectors(tmp_path, "library")[0][0][-1] == bytes((7, 8, 9))


@pytest.mark.parametrize("corruption", ("shape", "nonfinite", "range", "code"))
def test_startup_reports_invalid_quantizer_or_codes_as_corrupt(
    tmp_path: Path, corruption: str
) -> None:
    version, registry = _single_export(tmp_path)
    import_vectors(version, registry, "library", dry_run=False)
    store = registry.open("library")
    with store.transaction() as connection:
        if corruption == "code":
            connection.execute("UPDATE library_vectors SET code=x'00'")
        else:
            payload = {
                "shape": b"\x00",
                "nonfinite": np.full(3, np.nan, np.float32).tobytes(),
                "range": -np.ones(3, np.float32),
            }[corruption]
            if isinstance(payload, np.ndarray):
                payload = payload.tobytes()
            connection.execute("UPDATE library_vector_parameters SET ranges=?", (payload,))
    store.close()
    manager = VectorIndexManager(registry)
    manager.load_all()
    assert manager.get("library") is None
    status = manager.statuses(["library"])[0]
    assert (status.vector_state, status.reason_code) == ("corrupt", "vector_index_corrupt")


def test_parameter_write_rejects_invalid_values_without_replacing_existing(tmp_path: Path) -> None:
    store = LibraryRegistry(tmp_path).open("library")
    with pytest.raises(ValueError, match="invalid dimensions or values"):
        store_vector_parameters(store.connection, 3, "synthetic", np.zeros(2), np.zeros((2, 3)))
    assert (
        store.connection.execute("SELECT count(*) FROM library_vector_parameters").fetchone()[0]
        == 0
    )
    store.close()


@pytest.mark.parametrize(
    ("key", "value", "message"),
    (
        ("format", 1, "Unsupported dense export"),
        ("codes", "../codes.npy", "Invalid array filename"),
        ("dimensions", 4, "arrays do not match"),
    ),
)
def test_import_rejects_malformed_export_before_writing(
    tmp_path: Path, key: str, value: object, message: str
) -> None:
    version, registry = _single_export(tmp_path)
    manifest_path = version / "bge_m3.numpy.manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest[key] = value
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match=message):
        import_vectors(version, registry, "library", dry_run=False)
    assert _vectors(tmp_path, "library") == ([], None)


def test_import_ignores_export_ids_missing_from_fulltext(tmp_path: Path) -> None:
    version, registry = _single_export(tmp_path)
    np.save(version / "ids.npy", np.asarray([999], np.int64), allow_pickle=False)
    assert import_vectors(version, registry, "library", dry_run=False)["written"] == 0


def test_move_rejects_source_codes_without_parameters_and_rolls_back(tmp_path: Path) -> None:
    add_passage(tmp_path, "origin", "doc-a", "synthetic passage")
    _add_movable_vector_and_visuals(tmp_path, "origin", "stable-doc-a")
    registry = LibraryRegistry(tmp_path)
    store = registry.open("origin")
    with store.transaction() as connection:
        connection.execute("DELETE FROM library_vector_parameters")
    store.close()
    before = _snapshot(tmp_path, "origin", "doc-a")
    with pytest.raises(sqlite3.IntegrityError, match="missing quantizer parameters"):
        move_document(registry, "origin", "destination", "doc-a")
    assert _snapshot(tmp_path, "origin", "doc-a") == before
    assert "destination" not in LibraryRegistry(tmp_path).labels()


def test_move_rejects_aliases_for_the_same_physical_store(tmp_path: Path) -> None:
    registry = LibraryRegistry(
        tmp_path, {"one": tmp_path / "same.sqlite3", "two": tmp_path / "same.sqlite3"}
    )
    registry.open("one").close()
    with pytest.raises(ValueError, match="different stores"):
        move_document(registry, "one", "two", "doc")


def test_faiss_load_requires_parameters_and_supports_store_constructor(tmp_path: Path) -> None:
    from library_search_service.storage.library import LibraryStore

    store = LibraryStore.open(tmp_path, "library")
    with pytest.raises(ValueError, match="parameters are missing"):
        load_faiss_index(store.connection)
    store.close()


def test_existing_passages_get_backend_compatible_global_ids(tmp_path: Path) -> None:
    path = tmp_path / "existing.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE chunks(
               id INTEGER PRIMARY KEY, document_key TEXT, source_digest TEXT, file_name TEXT,
               page_index INTEGER, page INTEGER, page_label TEXT, section TEXT,
               locator_kind TEXT, content TEXT, search_view TEXT, block_ids TEXT,
               page_source TEXT, alignment_score REAL, alignment_method TEXT, reference_text TEXT
           )"""
    )
    connection.execute(
        "INSERT INTO chunks VALUES (4, 'doc', 'source', 'name', 7, 8, '8', 'section', 'page', 'body', '', '[]', NULL, NULL, NULL, '')"
    )
    connection.commit()
    connection.close()
    store = LibraryRegistry(tmp_path).open("existing")
    row = store.connection.execute(
        """SELECT chunk_id, internal_chunk_id, row_id, content_fingerprint
           FROM library_passages"""
    ).fetchone()
    expected = hashlib.sha256(b"doc|page|7|section|body").hexdigest()[:32]
    assert (row[0], row[1]) == (expected, 4)
    assert row[2] > 0
    assert row[3] == content_fingerprint("body")
    store.close()


def test_document_setting_upsert_and_missing_move_behaviour(tmp_path: Path) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("library")
    store.register_document("doc", True)
    store.register_document("doc", False)
    assert (
        store.connection.execute(
            "SELECT vector_enabled FROM library_documents WHERE document_key='doc'"
        ).fetchone()[0]
        == 0
    )
    store.close()
    with pytest.raises(FileNotFoundError, match="does not exist"):
        registry.open("absent", create=False)
    add_passage(tmp_path, "source", "existing", "synthetic")
    assert move_document(registry, "source", "target", "missing") == 0
    assert "target" not in registry.labels()
    with pytest.raises(ValueError, match="must differ"):
        move_document(registry, "source", "source", "existing")


def _add_indexed_passage(registry: LibraryRegistry, label: str, document: str, text: str) -> str:
    chunk_id = add_passage(registry.root, label, document, text, registry=registry)
    store = registry.open(label)
    try:
        passage = store.connection.execute(
            "SELECT row_id, content_fingerprint FROM library_passages WHERE chunk_id=?",
            (chunk_id,),
        ).fetchone()
        with store.transaction() as connection:
            store_vector_parameters(
                connection,
                3,
                "synthetic-model",
                np.zeros(3, dtype=np.float32),
                np.asarray([[0, 0, 0], [1, 1, 1]], dtype=np.float32),
            )
            connection.execute(
                "INSERT INTO library_vectors VALUES (?, ?, ?, ?)",
                (passage[0], chunk_id, passage[1], bytes((7, 8, 9))),
            )
            connection.execute(
                "UPDATE library_passages SET vector_pending=0 WHERE chunk_id=?",
                (chunk_id,),
            )
    finally:
        store.close()
    return chunk_id


def test_different_libraries_search_concurrently_without_global_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    import library_search_service.storage.index_manager as index_manager

    registry = LibraryRegistry(tmp_path)
    alpha_id = _add_indexed_passage(registry, "alpha", "doc-a", "alpha passage")
    beta_id = _add_indexed_passage(registry, "beta", "doc-b", "beta passage")
    manager = VectorIndexManager(registry)
    manager.load_all()

    barrier = threading.Barrier(2)
    original_search = index_manager.search

    def synchronized_search(index, identities, queries, limit):
        barrier.wait(timeout=2)
        return original_search(index, identities, queries, limit)

    monkeypatch.setattr(index_manager, "search", synchronized_search)
    results: dict[str, list[list[tuple[str, float]]]] = {}
    errors: list[BaseException] = []
    query = np.ones((1, 3), dtype=np.float32)

    def run(label: str) -> None:
        try:
            results[label] = manager.search(label, query, 1)
        except BaseException as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=("alpha",)),
        threading.Thread(target=run, args=("beta",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)
        assert not thread.is_alive()

    assert errors == []
    assert results["alpha"][0][0][0] == alpha_id
    assert results["beta"][0][0][0] == beta_id


def test_write_operation_does_not_block_search_on_same_library(tmp_path: Path) -> None:
    import threading

    registry = LibraryRegistry(tmp_path)
    alpha_id = _add_indexed_passage(registry, "alpha", "doc-a", "alpha passage")
    manager = VectorIndexManager(registry)
    manager.load_all()

    write_entered = threading.Event()
    release_write = threading.Event()
    writer_errors: list[BaseException] = []

    def blocking_op() -> str:
        write_entered.set()
        assert release_write.wait(timeout=5)
        return "done"

    def run_write() -> None:
        try:
            assert manager.write(["alpha"], blocking_op) == "done"
        except BaseException as exc:  # pragma: no cover - captured for assertion
            writer_errors.append(exc)

    writer = threading.Thread(target=run_write)
    writer.start()
    try:
        assert write_entered.wait(timeout=2)
        hits = manager.search("alpha", np.ones((1, 3), dtype=np.float32), 1)
        assert hits[0][0][0] == alpha_id
    finally:
        release_write.set()
        writer.join(timeout=5)
        assert not writer.is_alive()
    assert writer_errors == []


def test_load_all_clears_stale_index_and_failure_when_all_documents_disabled(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    _add_indexed_passage(registry, "alpha", "doc-a", "alpha passage")
    manager = VectorIndexManager(registry)
    manager.load_all()
    assert manager.get("alpha") is not None

    with manager._lock:
        manager._failures["alpha"] = "vector_index_corrupt"
    store = registry.open("alpha")
    try:
        store.register_document("doc-a", False)
    finally:
        store.close()

    manager.load_all()
    assert manager.get("alpha") is None
    status = manager.statuses(["alpha"])[0]
    assert (status.vector_state, status.reason_code) == ("disabled", "none")


def test_library_vector_order_table_not_created(tmp_path: Path) -> None:
    from library_search_service.storage.library import STORAGE_TABLES

    assert "library_vector_order" not in STORAGE_TABLES
    registry = LibraryRegistry(tmp_path)
    store = registry.open("fresh")
    try:
        tables = {
            str(row[0])
            for row in store.connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        store.close()
    assert "library_vector_order" not in tables


def test_allocate_row_ids_batches_in_single_transaction_and_handles_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from library_search_service.storage import library as library_module
    from library_search_service.storage.library import (
        add_document,
        allocate_row_id,
        allocate_row_ids,
    )

    assert allocate_row_ids(tmp_path, 0) == []
    assert not (tmp_path / "service-row-ids.sqlite3").exists()
    with pytest.raises(ValueError, match="non-negative"):
        allocate_row_ids(tmp_path, -1)

    assert allocate_row_ids(tmp_path, 5) == [1, 2, 3, 4, 5]
    assert allocate_row_ids(tmp_path, 3) == [6, 7, 8]
    assert allocate_row_id(tmp_path) == 9

    registry = LibraryRegistry(tmp_path)
    counts: list[int] = []
    original = library_module.allocate_row_ids

    def tracked(root: Path, count: int) -> list[int]:
        counts.append(count)
        return original(root, count)

    monkeypatch.setattr(library_module, "allocate_row_ids", tracked)
    passages = [
        {
            "chunk_id": f"c-{index}",
            "source_digest": "digest",
            "file_name": "file.pdf",
            "page_index": index,
            "page": index + 1,
            "page_label": str(index + 1),
            "section": None,
            "locator_kind": "page",
            "text": f"text {index}",
            "search_view": f"text {index}",
            "block_ids": [],
            "page_source": None,
            "alignment_score": None,
            "alignment_method": None,
            "reference_text": "",
        }
        for index in range(4)
    ]
    assert add_document(registry, "batched", "doc-1", True, passages, []) == 4
    assert counts == [4]
    store = registry.open("batched")
    try:
        stored_ids = [
            int(row[0])
            for row in store.connection.execute(
                "SELECT row_id FROM library_passages ORDER BY row_id"
            )
        ]
    finally:
        store.close()
    assert stored_ids == [10, 11, 12, 13]


def test_ensure_schema_adopts_legacy_chunks_in_single_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from library_search_service.storage import library as library_module

    legacy_path = tmp_path / "legacy.sqlite3"
    connection = sqlite3.connect(legacy_path)
    connection.execute(
        """CREATE TABLE chunks(
               id INTEGER PRIMARY KEY, document_key TEXT, source_digest TEXT, file_name TEXT,
               page_index INTEGER, page INTEGER, page_label TEXT, section TEXT,
               locator_kind TEXT, content TEXT, search_view TEXT, block_ids TEXT,
               page_source TEXT, alignment_score REAL, alignment_method TEXT, reference_text TEXT
           )"""
    )
    connection.executemany(
        """INSERT INTO chunks VALUES (?, 'doc', 'source', 'name', ?, ?, ?, NULL, 'page', ?, '', '[]', NULL, NULL, NULL, '')""",
        [(i, i, i + 1, str(i + 1), f"body {i}") for i in range(1, 6)],
    )
    connection.commit()
    connection.close()

    counts: list[int] = []
    original = library_module.allocate_row_ids

    def tracked(root: Path, count: int) -> list[int]:
        counts.append(count)
        return original(root, count)

    monkeypatch.setattr(library_module, "allocate_row_ids", tracked)
    registry = LibraryRegistry(tmp_path)
    store = registry.open("legacy")
    try:
        rows = store.connection.execute(
            "SELECT row_id, vector_pending FROM library_passages ORDER BY internal_chunk_id"
        ).fetchall()
    finally:
        store.close()

    assert counts == [5]
    assert [(int(row_id), int(pending)) for row_id, pending in rows] == [
        (1, 1),
        (2, 1),
        (3, 1),
        (4, 1),
        (5, 1),
    ]


def test_allocate_row_ids_handles_missing_sqlite_sequence_entry(tmp_path: Path) -> None:
    from library_search_service.storage.library import allocate_row_ids

    catalog = tmp_path / "service-row-ids.sqlite3"
    connection = sqlite3.connect(catalog)
    connection.execute("CREATE TABLE row_ids (row_id INTEGER PRIMARY KEY AUTOINCREMENT)")
    connection.execute("INSERT INTO row_ids(row_id) VALUES (5)")
    connection.execute("DELETE FROM sqlite_sequence WHERE name='row_ids'")
    connection.commit()
    connection.close()

    assert allocate_row_ids(tmp_path, 3) == [6, 7, 8]
    assert allocate_row_ids(tmp_path, 2) == [9, 10]


def test_read_owned_store_skips_corrupted_sibling_libraries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from library_search_service.storage.read import ReadFailure, _owned_store

    registry = LibraryRegistry(tmp_path)
    add_passage(tmp_path, "target-lib", "doc-a", "synthetic target")
    add_passage(tmp_path, "broken-open", "doc-b", "synthetic open failure")
    add_passage(tmp_path, "broken-query", "doc-c", "synthetic query failure")
    foreign_chunk = add_passage(tmp_path, "other-valid", "doc-d", "synthetic foreign passage")

    # Drop the table ahead of time so the read-only query fails with sqlite3.Error.
    broken_store = registry.open("broken-query", create=False)
    broken_store.connection.execute("DROP TABLE library_passages")
    broken_store.connection.commit()
    broken_store.close()

    missing_passage_id = "missing-chunk-id"
    original_open = registry.open

    def patched_open(label: str, *, create: bool = True, read_only: bool = False):
        if label == "broken-open" and read_only:
            raise OSError("sibling unreadable")
        return original_open(label, create=create, read_only=read_only)

    monkeypatch.setattr(registry, "open", patched_open)
    store = _owned_store(registry, "target-lib", None, [missing_passage_id])
    try:
        assert store is not None
        assert store.label == "target-lib"
        docs = [
            row[0] for row in store.connection.execute("SELECT document_key FROM library_documents")
        ]
        assert docs == ["doc-a"]
    finally:
        store.close()

    with pytest.raises(ReadFailure) as exc_info:
        _owned_store(registry, "target-lib", None, [foreign_chunk])
    assert exc_info.value.code == "document_not_found"


def test_legacy_database_without_clipped_ratio_column_migrates_safely(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy-clip.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE library_documents (
                document_key TEXT PRIMARY KEY,
                vector_enabled INTEGER NOT NULL CHECK(vector_enabled IN (0, 1))
            );
            CREATE TABLE library_vector_parameters (
                singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                dimensions INTEGER NOT NULL,
                model_id TEXT NOT NULL,
                centroid BLOB NOT NULL,
                minima BLOB NOT NULL,
                ranges BLOB NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO library_documents(document_key, vector_enabled) VALUES ('d1', 1);
            INSERT INTO library_vector_parameters(
                singleton, dimensions, model_id, centroid, minima, ranges
            ) VALUES (1, 4, 'model-a', zeroblob(16), zeroblob(16), zeroblob(16));
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY,
                document_key TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                file_name TEXT NOT NULL,
                page_index INTEGER,
                page INTEGER,
                page_label TEXT,
                section TEXT,
                locator_kind TEXT NOT NULL,
                content TEXT NOT NULL,
                search_view TEXT NOT NULL DEFAULT '',
                block_ids TEXT NOT NULL DEFAULT '[]',
                page_source TEXT,
                alignment_score REAL,
                alignment_method TEXT,
                reference_text TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE library_passages (
                chunk_id TEXT PRIMARY KEY,
                internal_chunk_id INTEGER NOT NULL UNIQUE,
                document_key TEXT NOT NULL,
                row_id INTEGER NOT NULL UNIQUE,
                content_fingerprint TEXT NOT NULL,
                vector_pending INTEGER NOT NULL DEFAULT 0 CHECK(vector_pending IN (0, 1))
            );
            CREATE TABLE library_vectors (
                row_id INTEGER PRIMARY KEY,
                chunk_id TEXT NOT NULL UNIQUE,
                content_fingerprint TEXT NOT NULL,
                code BLOB NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Read-only status works even before writable migration runs.
    registry = LibraryRegistry(tmp_path)
    manager = VectorIndexManager(registry, expected_model_id="model-b")
    manager._loading = False
    legacy_status = manager.statuses(["legacy-clip"])[0]
    assert legacy_status.vector_state == "model_mismatch"
    assert legacy_status.reason_code == "vector_model_mismatch"
    assert legacy_status.clipped_ratio is None

    # Opening writable adds clipped_ratio column cleanly.
    store = registry.open("legacy-clip")
    try:
        columns = {
            str(row[1])
            for row in store.connection.execute("PRAGMA table_info(library_vector_parameters)")
        }
        assert "clipped_ratio" in columns
    finally:
        store.close()


def test_status_without_vector_parameters_row_reports_missing_and_none_clipped_ratio(
    tmp_path: Path,
) -> None:
    registry = LibraryRegistry(tmp_path)
    store = registry.open("no-params")
    try:
        store.register_document("d1", True)
    finally:
        store.close()

    manager = VectorIndexManager(registry, expected_model_id="model-a")
    manager.load_all()
    status = manager.statuses(["no-params"])[0]
    assert status.vector_state == "missing"
    assert status.reason_code == "vector_index_missing"
    assert status.clipped_ratio is None


def _backend_export(root: Path) -> Path:
    root.mkdir()
    version, _ = _single_export(root)
    return version


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _catalog_locations(service_root: Path) -> list[tuple[str, str]]:
    with sqlite3.connect(service_root / "service-row-ids.sqlite3") as connection:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='library_locations'"
        ).fetchone():
            return []
        return [
            tuple(row) for row in connection.execute("SELECT label, path FROM library_locations")
        ]


@pytest.mark.parametrize("legacy", [True, False])
def test_id_map_export_uses_persisted_ids_and_leaves_inputs_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    version = _backend_export(tmp_path / "backend")
    if legacy:
        with closing(sqlite3.connect(version / FULLTEXT_DATABASE)) as connection, connection:
            for table in (
                "library_vectors",
                "library_vector_parameters",
                "library_passages",
                "library_documents",
            ):
                connection.execute(f"DROP TABLE {table}")
            connection.execute("PRAGMA user_version=0")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)

    def forbidden(*args):
        pytest.fail("Export must not derive new ids")

    monkeypatch.setattr(importer, "deterministic_import_id", forbidden)
    before = (_tree_bytes(version), _tree_bytes(root))
    output = tmp_path / "private.json"
    importer.export_id_map(version, root, "library", output)
    payload = json.loads(output.read_text())
    assert payload["format"] == "gradus-private-library-id-map"
    assert payload["version"] == 1
    assert payload["library_label"] == "library"
    assert payload["full_migration_ready"] is False
    with closing(sqlite3.connect(root / importer.SERVICE_CATALOG)) as connection:
        stored = connection.execute(
            "SELECT entity_kind, old_id, new_id FROM library_id_map ORDER BY entity_kind, old_id"
        ).fetchall()
    assert payload["mappings"] == [
        {"entity_kind": kind, "old_id": old, "new_id": new} for kind, old, new in stored
    ]
    assert {row["entity_kind"] for row in payload["mappings"]} == {"document", "passage"}
    for role, path in (
        ("source", version / FULLTEXT_DATABASE),
        ("target", root / "library.sqlite3"),
        ("catalog", root / importer.SERVICE_CATALOG),
    ):
        assert payload["snapshots_sha256"][role] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert output.stat().st_mode & 0o777 == 0o600
    repeat = tmp_path / "repeat.json"
    importer.export_id_map(version, root, "library", repeat)
    assert output.read_bytes() == repeat.read_bytes()
    assert (_tree_bytes(version), _tree_bytes(root)) == before
    with pytest.raises(ValueError, match="already exists"):
        importer.export_id_map(version, root, "library", output)
    assert output.read_bytes() == repeat.read_bytes()


@pytest.mark.parametrize("empty", [True, False])
def test_id_map_export_cli_reports_only_success_and_preserves_empty_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], empty: bool
) -> None:
    version = _backend_export(tmp_path / "backend")
    if empty:
        (version / importer.DENSE_MANIFEST).unlink()
        with closing(sqlite3.connect(version / FULLTEXT_DATABASE)) as connection, connection:
            for table in ("chunks", "chunks_fts", "library_passages", "library_documents"):
                connection.execute(f"DELETE FROM {table}")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    before = (_tree_bytes(version), _tree_bytes(root))
    output = tmp_path / "private.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_library_vectors.py",
            "--version-dir",
            str(version),
            "--store-root",
            str(root),
            "--library-id",
            "library",
            "--export-id-map",
            str(output),
        ],
    )
    assert import_main() == 0
    captured = capsys.readouterr()
    assert captured.out == '{"exported": true, "full_migration_ready": false}\n'
    assert captured.err == ""
    payload = json.loads(output.read_text())
    assert payload["full_migration_ready"] is False
    assert len(payload["mappings"]) == (0 if empty else 2)
    assert (_tree_bytes(version), _tree_bytes(root)) == before


def test_id_map_export_cli_redacts_filesystem_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    version = _backend_export(tmp_path / "backend")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_library_vectors.py",
            "--version-dir",
            str(version),
            "--store-root",
            str(root),
            "--library-id",
            "library",
            "--export-id-map",
            str(tmp_path / "private.json"),
        ],
    )

    def fail(_path):
        raise OSError("/synthetic/private/path must not be disclosed")

    monkeypatch.setattr(Path, "is_symlink", fail)
    assert import_main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "ID map export refused: inputs or publication could not be verified.\n"


@pytest.mark.parametrize("destination", ["source", "target", "dangling"])
def test_id_map_export_never_publishes_in_inputs_or_over_symlinks(
    tmp_path: Path, destination: str
) -> None:
    version = _backend_export(tmp_path / "backend")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    output = {
        "source": version / "private.json",
        "target": root / "private.json",
        "dangling": tmp_path / "private.json",
    }[destination]
    if destination == "dangling":
        output.symlink_to(tmp_path / "absent")
    before = (_tree_bytes(version), _tree_bytes(root))
    with pytest.raises(ValueError, match="outside input|already exists"):
        importer.export_id_map(version, root, "library", output)
    assert not output.is_file()
    assert (_tree_bytes(version), _tree_bytes(root)) == before


@pytest.mark.parametrize(
    "fault",
    [
        "marker",
        "missing-map",
        "extra-map",
        "wrong-target-id",
        "source-change",
        "target-change",
        "source-version",
        "target-version",
        "catalog-version",
        "partial",
        "journal",
        "wal",
        "missing-target",
        "location",
        "move",
        "corrupt",
        "ambiguous-map",
        "invalid-map",
        "symlink",
        "target-document",
        "source-document",
        "source-passage-metadata",
        "source-passage-key",
        "source-extra-passage",
        "missing-document-map",
        "empty-source-passage-id",
    ],
)
def test_id_map_export_refuses_unverifiable_inputs_without_disclosure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    version = _backend_export(tmp_path / "backend")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    catalog = root / importer.SERVICE_CATALOG
    target = root / "library.sqlite3"
    source = version / FULLTEXT_DATABASE
    database, statement = {
        "marker": (catalog, "DELETE FROM library_import_done"),
        "missing-map": (catalog, "DELETE FROM library_id_map WHERE entity_kind='passage'"),
        "extra-map": (
            catalog,
            "INSERT INTO library_id_map VALUES ('library', 'passage', 'extra-old', 'extra-new')",
        ),
        "wrong-target-id": (target, "UPDATE library_passages SET chunk_id='not-authoritative'"),
        "source-change": (source, "UPDATE chunks SET content='changed source'"),
        "target-change": (target, "UPDATE chunks SET content='changed target'"),
        "source-version": (source, "PRAGMA user_version=987"),
        "target-version": (target, "PRAGMA user_version=987"),
        "catalog-version": (catalog, "PRAGMA user_version=987"),
        "location": (
            catalog,
            "INSERT INTO library_locations VALUES ('library', '/synthetic/private/location')",
        ),
        "move": (
            catalog,
            "INSERT INTO move_targets VALUES ('/synthetic/source', '/synthetic/target')",
        ),
        "target-document": (target, "INSERT INTO library_documents VALUES ('extra', 0)"),
        "source-document": (source, "INSERT INTO library_documents VALUES ('extra', 0)"),
        "source-passage-metadata": (
            source,
            "UPDATE library_passages SET content_fingerprint='wrong'",
        ),
        "source-passage-key": (source, "UPDATE library_passages SET chunk_id='unmapped'"),
        "empty-source-passage-id": (source, "UPDATE library_passages SET chunk_id=''"),
        "source-extra-passage": (
            source,
            "INSERT INTO library_passages VALUES ('extra', 999, 'doc-a', 999, 'wrong', 0)",
        ),
        "missing-document-map": (
            catalog,
            "DELETE FROM library_id_map WHERE entity_kind='document'",
        ),
    }.get(fault, (None, None))
    if database is not None:
        with closing(sqlite3.connect(database)) as connection, connection:
            if fault == "location":
                connection.execute(
                    "CREATE TABLE library_locations (label TEXT PRIMARY KEY, path TEXT NOT NULL)"
                )
            if fault == "move":
                connection.execute(
                    "CREATE TABLE move_targets (source_path TEXT NOT NULL, target_path TEXT PRIMARY KEY)"
                )
            connection.execute(statement)
    elif fault in {"ambiguous-map", "invalid-map"}:
        with closing(sqlite3.connect(catalog)) as connection, connection:
            connection.execute("ALTER TABLE library_id_map RENAME TO saved_map")
            connection.execute("CREATE TABLE library_id_map AS SELECT * FROM saved_map")
            if fault == "ambiguous-map":
                connection.execute("INSERT INTO library_id_map SELECT * FROM saved_map")
            else:
                connection.execute("UPDATE library_id_map SET entity_kind='unsupported'")
    elif fault == "partial":
        target.with_suffix(".sqlite3.partial").touch()
    elif fault == "journal":
        Path(f"{target}-journal").touch()
    elif fault == "wal":
        with closing(sqlite3.connect(target)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
    elif fault == "missing-target":
        target.unlink()
    elif fault == "corrupt":
        target.write_bytes(b"not a database")
    elif fault == "symlink":
        saved = tmp_path / "saved.sqlite3"
        target.rename(saved)
        target.symlink_to(saved)
    before = (_tree_bytes(version), _tree_bytes(root))
    output = tmp_path / "private.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_library_vectors.py",
            "--version-dir",
            str(version),
            "--store-root",
            str(root),
            "--library-id",
            "library",
            "--export-id-map",
            str(output),
        ],
    )
    assert import_main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "ID map export refused: inputs or publication could not be verified.\n"
    assert not output.exists()
    assert (_tree_bytes(version), _tree_bytes(root)) == before


@pytest.mark.parametrize("journal_mode", ["WAL", "DELETE"])
@pytest.mark.parametrize("sidecars", [(), ("-wal",), ("-shm",), ("-wal", "-shm"), ("-journal",)])
def test_id_map_export_accepts_checkpointed_source_without_changing_inputs(
    tmp_path: Path, journal_mode: str, sidecars: tuple[str, ...]
) -> None:
    version = _backend_export(tmp_path / "backend")
    source = version / FULLTEXT_DATABASE
    with closing(sqlite3.connect(source)) as connection:
        assert connection.execute(f"PRAGMA journal_mode={journal_mode}").fetchone() == (
            journal_mode.lower(),
        )
    for suffix in sidecars:
        Path(f"{source}{suffix}").write_bytes(
            b"synthetic shared memory" if suffix == "-shm" else b""
        )
    assert source.read_bytes()[18] == (2 if journal_mode == "WAL" else 1)
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    before = (_tree_bytes(version), _tree_bytes(root))
    output = tmp_path / "private.json"
    importer.export_id_map(version, root, "library", output)
    assert json.loads(output.read_text())["mappings"] == [
        {
            "entity_kind": kind,
            "old_id": old,
            "new_id": deterministic_import_id("library", kind, old),
        }
        for kind, old in (("document", "doc-a"), ("passage", "stable-doc-a"))
    ]
    assert (_tree_bytes(version), _tree_bytes(root)) == before


@pytest.mark.parametrize("database", ["library.sqlite3", "service-row-ids.sqlite3"])
@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_id_map_export_refuses_service_sidecars_even_when_empty(
    tmp_path: Path, database: str, suffix: str
) -> None:
    version = _backend_export(tmp_path / "backend")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    (root / f"{database}{suffix}").touch()
    before = (_tree_bytes(version), _tree_bytes(root))
    output = tmp_path / "private.json"
    with pytest.raises(ValueError, match="offline inputs"):
        importer.export_id_map(version, root, "library", output)
    assert not output.exists()
    assert (_tree_bytes(version), _tree_bytes(root)) == before


@pytest.mark.parametrize("journal_mode", ["WAL", "DELETE"])
@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_id_map_export_refuses_nonempty_source_logs_without_changing_inputs(
    tmp_path: Path, journal_mode: str, suffix: str
) -> None:
    version = _backend_export(tmp_path / "backend")
    source = version / FULLTEXT_DATABASE
    with closing(sqlite3.connect(source)) as connection:
        connection.execute(f"PRAGMA journal_mode={journal_mode}")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    Path(f"{source}{suffix}").write_bytes(b"synthetic uncheckpointed log")
    before = (_tree_bytes(version), _tree_bytes(root))
    output = tmp_path / "private.json"
    with pytest.raises(ValueError, match="offline inputs"):
        importer.export_id_map(version, root, "library", output)
    assert not output.exists()
    assert (_tree_bytes(version), _tree_bytes(root)) == before


@pytest.mark.parametrize("metadata", ["legacy", "retained", "all"])
@pytest.mark.parametrize("dense", [True, False])
def test_id_map_export_maps_deduplicated_passages_once(
    tmp_path: Path, metadata: str, dense: bool
) -> None:
    version = _identical_export(tmp_path / "backend", dense=dense)
    if metadata != "legacy":
        registry = LibraryRegistry(tmp_path / "backend", {"library": version / FULLTEXT_DATABASE})
        registry.open("library", create=False).close()
    if metadata == "all":
        with closing(sqlite3.connect(version / FULLTEXT_DATABASE)) as connection, connection:
            connection.executemany(
                "INSERT INTO library_passages VALUES (?, ?, ?, ?, ?, 0)",
                [
                    (
                        f"discarded-{internal}",
                        internal,
                        document,
                        100 + internal,
                        hashlib.sha256(b"synthetic original").hexdigest(),
                    )
                    for internal, document in ((2, "doc-a"), (3, "doc-a"), (5, "doc-b"))
                ],
            )
    root = tmp_path / "service"
    result, _ = import_library(version, root, "library", dry_run=False)
    assert result["duplicates_removed"] == 3
    before = (_tree_bytes(version), _tree_bytes(root))
    output = tmp_path / "private.json"
    importer.export_id_map(version, root, "library", output)
    passages = {
        hashlib.sha256(f"{document}|page|None|None|synthetic original".encode()).hexdigest()[:32]
        for document in ("doc-a", "doc-b")
    }
    expected = [
        {
            "entity_kind": kind,
            "old_id": old,
            "new_id": deterministic_import_id("library", kind, old),
        }
        for kind, ids in (("document", ["doc-a", "doc-b"]), ("passage", sorted(passages)))
        for old in ids
    ]
    assert json.loads(output.read_text())["mappings"] == expected
    with closing(sqlite3.connect(root / "library.sqlite3")) as connection:
        assert connection.execute("SELECT id FROM chunks ORDER BY id").fetchall() == [(1,), (4,)]
        assert set(connection.execute("SELECT chunk_id FROM library_passages")) == {
            (row["new_id"],) for row in expected if row["entity_kind"] == "passage"
        }
    assert (_tree_bytes(version), _tree_bytes(root)) == before


@pytest.mark.parametrize("initialized", [True, False])
@pytest.mark.parametrize(
    "change",
    [
        "document_key='doc-b'",
        "locator_kind='section'",
        "page_index=9",
        "section='different section'",
        "content='different content'",
    ],
)
def test_id_map_export_refuses_nonidentical_removed_source_passages(
    tmp_path: Path, initialized: bool, change: str
) -> None:
    version = _identical_export(tmp_path / "backend", dense=False)
    if initialized:
        registry = LibraryRegistry(tmp_path / "backend", {"library": version / FULLTEXT_DATABASE})
        registry.open("library", create=False).close()
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    with closing(sqlite3.connect(version / FULLTEXT_DATABASE)) as connection, connection:
        connection.execute(f"UPDATE chunks SET {change} WHERE id=2")
    before = (_tree_bytes(version), _tree_bytes(root))
    with pytest.raises(ValueError, match="Source and target passages differ"):
        importer.export_id_map(version, root, "library", tmp_path / "private.json")
    assert not (tmp_path / "private.json").exists()
    assert (_tree_bytes(version), _tree_bytes(root)) == before


def test_id_map_export_rejects_invalid_label_without_creating_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid library label"):
        importer.export_id_map(
            tmp_path / "absent-source",
            tmp_path / "absent-target",
            "../escape",
            tmp_path / "private.json",
        )
    assert list(tmp_path.iterdir()) == []


def test_id_map_export_rejects_swapped_mappings_for_empty_documents(tmp_path: Path) -> None:
    version = _backend_export(tmp_path / "backend")
    database = version / FULLTEXT_DATABASE
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, 0)",
            [("empty-a",), ("empty-b",)],
        )
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    catalog = root / importer.SERVICE_CATALOG
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute(
            "SELECT c.document_key, p.document_key, p.chunk_id FROM chunks c "
            "JOIN library_passages p ON p.internal_chunk_id=c.id"
        ).fetchall() == [("doc-a", "doc-a", "stable-doc-a")]
    document_ids = read_migration_id_map(root, "library")["document"]
    with closing(sqlite3.connect(root / "library.sqlite3")) as connection:
        assert connection.execute("SELECT document_key FROM library_passages").fetchall() == [
            (document_ids["doc-a"],)
        ]
        assert connection.execute("SELECT count(*) FROM library_documents").fetchone() == (3,)
    with closing(sqlite3.connect(catalog)) as connection, connection:
        first, second = connection.execute(
            "SELECT old_id, new_id FROM library_id_map "
            "WHERE library_label='library' AND entity_kind='document' "
            "AND old_id IN ('empty-a', 'empty-b') ORDER BY old_id"
        ).fetchall()
        assert [row[0] for row in (first, second)] == ["empty-a", "empty-b"]
        connection.execute(
            "UPDATE library_id_map SET new_id='temporary-id' "
            "WHERE library_label='library' AND entity_kind='document' AND old_id=?",
            (first[0],),
        )
        connection.execute(
            "UPDATE library_id_map SET new_id=? "
            "WHERE library_label='library' AND entity_kind='document' AND old_id=?",
            (first[1], second[0]),
        )
        connection.execute(
            "UPDATE library_id_map SET new_id=? "
            "WHERE library_label='library' AND entity_kind='document' AND old_id=?",
            (second[1], first[0]),
        )
    before = (_tree_bytes(version), _tree_bytes(root))
    with pytest.raises(ValueError, match="no passage ownership evidence"):
        importer.export_id_map(version, root, "library", tmp_path / "private.json")
    assert not (tmp_path / "private.json").exists()
    assert (_tree_bytes(version), _tree_bytes(root)) == before


@pytest.mark.parametrize("race", ["input", "output"])
def test_id_map_export_refuses_changes_or_publication_races(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, race: str
) -> None:
    version = _backend_export(tmp_path / "backend")
    root = tmp_path / "service"
    import_library(version, root, "library", dry_run=False)
    output = tmp_path / "private.json"
    snapshot = importer._export_snapshot
    calls = 0

    def change(paths):
        nonlocal calls
        calls += 1
        if calls == 2:
            if race == "input":
                with closing(sqlite3.connect(paths[2])) as connection, connection:
                    connection.execute("DELETE FROM library_import_done")
            else:
                output.write_text("existing private output")
        return snapshot(paths)

    monkeypatch.setattr(importer, "_export_snapshot", change)
    with pytest.raises((ValueError, FileExistsError), match="changed|exists"):
        importer.export_id_map(version, root, "library", output)
    if race == "output":
        assert output.read_text() == "existing private output"
    else:
        assert not output.exists()
    assert {p.name for p in tmp_path.iterdir()} == (
        {"backend", "service", "private.json"} if race == "output" else {"backend", "service"}
    )


@pytest.mark.parametrize("option", ["--dry-run", "--refresh-search-terms"])
def test_id_map_export_cli_rejects_mutating_or_preview_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: str
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_library_vectors.py",
            "--version-dir",
            str(tmp_path),
            "--store-root",
            str(tmp_path),
            "--library-id",
            "library",
            "--export-id-map",
            str(tmp_path / "private.json"),
            option,
        ],
    )
    with pytest.raises(SystemExit) as exc:
        import_main()
    assert exc.value.code == 2
    assert not (tmp_path / "private.json").exists()


def test_import_library_serves_a_copy_and_never_writes_the_backend_version(
    tmp_path: Path,
) -> None:
    version = _backend_export(tmp_path / "backend")
    backend_before = _tree_bytes(tmp_path / "backend")
    service_root = tmp_path / "service"

    result, document_ids = import_library(version, service_root, "library", dry_run=False)

    assert (result["written"], result["documents"], result["passages"]) == (1, 1, 1)
    assert result["copied_bytes"] == (version / FULLTEXT_DATABASE).stat().st_size
    assert document_ids == {"doc-a": deterministic_import_id("library", "document", "doc-a")}
    assert _tree_bytes(tmp_path / "backend") == backend_before
    assert (service_root / "library.sqlite3").is_file()
    assert _catalog_locations(service_root) == []
    # A service started on its own data directory finds and loads the copy.
    manager = VectorIndexManager(LibraryRegistry(service_root))
    manager.load_all()
    assert manager.statuses(["library"])[0].vector_state == "ready"

    served = _tree_bytes(service_root)
    repeat, _ = import_library(version, service_root, "library", dry_run=False)
    assert (repeat["written"], repeat["copied_bytes"]) == (0, 0)
    assert _tree_bytes(service_root) == served


def test_import_library_dry_run_reports_the_copy_and_writes_nothing(tmp_path: Path) -> None:
    version = _backend_export(tmp_path / "backend")
    backend_before = _tree_bytes(tmp_path / "backend")

    result, _ = import_library(version, tmp_path / "service", "library", dry_run=True)

    assert (result["matched"], result["written"], result["dry_run"]) == (1, 0, True)
    assert result["copied_bytes"] == (version / FULLTEXT_DATABASE).stat().st_size
    assert _tree_bytes(tmp_path / "backend") == backend_before
    assert not (tmp_path / "service").exists()


def test_import_library_drops_a_location_left_by_an_in_place_import(tmp_path: Path) -> None:
    version = _backend_export(tmp_path / "backend")
    service_root = tmp_path / "service"
    import_vectors(
        version,
        LibraryRegistry(service_root, {"library": version / FULLTEXT_DATABASE}),
        "library",
        dry_run=False,
    )
    assert [label for label, _ in _catalog_locations(service_root)] == ["library"]

    result, _ = import_library(version, service_root, "library", dry_run=False)

    assert result["written"] == 0
    assert _catalog_locations(service_root) == []
    store = LibraryRegistry(service_root).open("library", create=False, read_only=True)
    try:
        assert store.path == (service_root / "library.sqlite3").resolve()
    finally:
        store.close()


def test_import_library_without_dense_export_stays_keyword_only(tmp_path: Path) -> None:
    version = _backend_export(tmp_path / "backend")
    (version / "bge_m3.numpy.manifest.json").unlink()
    service_root = tmp_path / "service"

    result, _ = import_library(version, service_root, "library", dry_run=False)

    assert (result["matched"], result["written"], result["documents"]) == (0, 0, 1)
    manager = VectorIndexManager(LibraryRegistry(service_root))
    manager.load_all()
    status = manager.statuses(["library"])[0]
    assert (status.fulltext_available, status.vector_state) == (True, "missing")


def test_refresh_search_terms_restores_repeated_terms_once(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    version = backend / "published"
    version.mkdir(parents=True)
    registry = LibraryRegistry(backend, {"library": version / FULLTEXT_DATABASE})
    add_passage(backend, "library", "doc-a", "Kernels kernel matrix", registry=registry)
    with sqlite3.connect(version / FULLTEXT_DATABASE) as connection:
        # Earlier releases stored each term once per passage.
        connection.execute("UPDATE chunks_fts SET search_text='kernel matrix'")
    service_root = tmp_path / "service"

    preview, _ = import_library(version, service_root, "library", dry_run=True, search_terms=True)
    assert preview["search_terms"] == {"rows": 1, "changed": 1}
    assert not service_root.exists()

    result, _ = import_library(version, service_root, "library", dry_run=False, search_terms=True)
    assert result["search_terms"] == {"rows": 1, "changed": 1}
    with sqlite3.connect(service_root / "library.sqlite3") as connection:
        assert connection.execute("SELECT search_text FROM chunks_fts").fetchall() == [
            ("kernel kernel matrix",)
        ]
    with sqlite3.connect(version / FULLTEXT_DATABASE) as connection:
        assert connection.execute("SELECT search_text FROM chunks_fts").fetchall() == [
            ("kernel matrix",)
        ]

    repeat, _ = import_library(version, service_root, "library", dry_run=False, search_terms=True)
    assert repeat["search_terms"] == {"rows": 1, "changed": 0}


def test_import_library_rejects_an_invalid_label_or_missing_database(tmp_path: Path) -> None:
    version = _backend_export(tmp_path / "backend")
    with pytest.raises(ValueError, match="Invalid library label"):
        import_library(version, tmp_path / "service", "../escape", dry_run=True)
    with pytest.raises(FileNotFoundError, match="no full-text database"):
        import_library(tmp_path, tmp_path / "service", "library", dry_run=True)


def test_rejected_import_leaves_no_copy_to_serve_or_reuse(tmp_path: Path) -> None:
    version = _backend_export(tmp_path / "backend")
    with sqlite3.connect(version / FULLTEXT_DATABASE) as connection:
        connection.execute("UPDATE chunks SET content='synthetic changed after export'")
    service_root = tmp_path / "service"

    with pytest.raises(ValueError, match="fingerprint does not match"):
        import_library(version, service_root, "library", dry_run=False)

    assert LibraryRegistry(service_root).labels() == []
    assert not any(path.name.startswith("library.sqlite3") for path in service_root.iterdir())


def _wal_only_export(root: Path) -> Path:
    """A version whose published text is only in an unmerged WAL beside the database."""
    staging = root.parent / "wal-writer"
    version = _backend_export(staging)
    database = version / FULLTEXT_DATABASE
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE chunks SET content='synthetic stale main file'")
    writer = sqlite3.connect(database, isolation_level=None)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("UPDATE chunks SET content='synthetic original'")
    # Copy while the writer still holds the log, as a backend that stopped uncleanly leaves it.
    copy = root / "published"
    copy.mkdir(parents=True)
    for path in version.iterdir():
        if not path.name.endswith("-shm"):
            copy.joinpath(path.name).write_bytes(path.read_bytes())
    writer.close()
    assert (copy / f"{FULLTEXT_DATABASE}-wal").stat().st_size
    return copy


def test_import_applies_an_unmerged_wal_from_a_read_only_version(tmp_path: Path) -> None:
    version = _wal_only_export(tmp_path / "backend")
    before = _tree_bytes(tmp_path / "backend")
    service_root = tmp_path / "service"
    version.chmod(0o555)
    try:
        preview, _ = import_library(version, service_root, "library", dry_run=True)
        result, _ = import_library(version, service_root, "library", dry_run=False)
    finally:
        version.chmod(0o755)

    assert (preview["matched"], result["matched"], result["written"]) == (1, 1, 1)
    assert preview["source_logs"] == ["-wal"]
    assert _tree_bytes(tmp_path / "backend") == before
    assert sorted(path.name for path in service_root.iterdir()) == [
        "library.sqlite3",
        "service-row-ids.sqlite3",
    ]
    with sqlite3.connect(service_root / "library.sqlite3") as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert connection.execute("SELECT content FROM chunks").fetchall() == [
            ("synthetic original",)
        ]


def test_dry_run_of_a_wal_database_in_a_writable_directory_leaves_no_log_files(
    tmp_path: Path,
) -> None:
    version = _backend_export(tmp_path / "backend")
    with sqlite3.connect(version / FULLTEXT_DATABASE) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
    before = _tree_bytes(tmp_path / "backend")

    preview, _ = import_library(version, tmp_path / "service", "library", dry_run=True)

    assert preview["matched"] == 1
    assert _tree_bytes(tmp_path / "backend") == before


def _exit_before_publish(version: str, service_root: str) -> None:
    importer._publish = lambda *_args: os._exit(74)
    import_library(Path(version), Path(service_root), "library", dry_run=False)


def test_process_exit_before_publish_leaves_nothing_for_the_service_to_load(
    tmp_path: Path,
) -> None:
    version = _backend_export(tmp_path / "backend")
    service_root = tmp_path / "service"
    process = multiprocessing.Process(
        target=_exit_before_publish, args=(str(version), str(service_root))
    )
    process.start()
    process.join(timeout=30)
    assert process.exitcode == 74

    assert LibraryRegistry(service_root).labels() == []
    manager = VectorIndexManager(LibraryRegistry(service_root))
    manager.load_all()
    assert manager.statuses(["library"])[0].fulltext_available is False

    result, _ = import_library(version, service_root, "library", dry_run=False)
    assert result["written"] == 1
    assert LibraryRegistry(service_root).labels() == ["library"]


def _keyword_only_export(root: Path) -> Path:
    """A legacy version with no service tables and no dense export."""
    version = _backend_export(root)
    (version / "bge_m3.numpy.manifest.json").unlink()
    with sqlite3.connect(version / FULLTEXT_DATABASE) as connection:
        for (table,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'library%'"
        ).fetchall():
            connection.execute(f"DROP TABLE {table}")
    return version


def _identical_export(root: Path, *, dense: bool) -> Path:
    version = _backend_export(root)
    database = version / FULLTEXT_DATABASE
    with sqlite3.connect(database) as connection:
        for (table,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'library%'"
        ).fetchall():
            connection.execute(f"DROP TABLE {table}")
        columns = [row[1] for row in connection.execute("PRAGMA table_info(chunks)")]
        original = list(connection.execute("SELECT * FROM chunks").fetchone())
        terms = connection.execute("SELECT search_text FROM chunks_fts").fetchone()[0]
        for internal_id, document in ((2, "doc-a"), (3, "doc-a"), (4, "doc-b"), (5, "doc-b")):
            row = original.copy()
            row[columns.index("id")] = internal_id
            row[columns.index("document_key")] = document
            connection.execute(f"INSERT INTO chunks VALUES ({','.join('?' for _ in row)})", row)
            connection.execute(
                "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                (internal_id, terms, document),
            )
    manifest_path = version / "bge_m3.numpy.manifest.json"
    if dense:
        manifest = json.loads(manifest_path.read_text())
        codes = np.load(version / manifest["codes"])
        np.save(version / manifest["codes"], np.repeat(codes, 5, axis=0))
        np.save(version / manifest["ids"], np.array([1, 2, 3, 4, 5], dtype=np.int64))
        manifest.update(count=5, fingerprint=_legacy_fingerprint(database))
        manifest_path.write_text(json.dumps(manifest))
    else:
        manifest_path.unlink()
    return version


@pytest.mark.parametrize("dense", [True, False])
@pytest.mark.parametrize("initialized", [True, False])
def test_identical_legacy_passages_are_counted_and_imported_once(
    tmp_path: Path, dense: bool, initialized: bool
) -> None:
    version = _identical_export(tmp_path / "backend", dense=dense)
    if initialized:
        legacy = LibraryRegistry(tmp_path / "backend", {"library": version / FULLTEXT_DATABASE})
        legacy.open("library", create=False).close()
    root = tmp_path / "service"
    original = _tree_bytes(version)

    preview, _ = import_library(version, root, "library", dry_run=True)
    assert preview["passages"] == 2
    assert preview["duplicates_removed"] == 3
    assert not root.exists()
    result, document_ids = import_library(
        version, root, "library", dry_run=False, search_terms=True
    )
    assert (result["passages"], result["duplicates_removed"]) == (2, 3)
    assert preview["matched"] == result["written"] == (2 if dense else 0)
    registry = LibraryRegistry(root)
    for _ in range(3):
        store = registry.open("library", create=False)
        store.close()
    with sqlite3.connect(root / "library.sqlite3") as connection:
        assert connection.execute("SELECT id FROM chunks ORDER BY id").fetchall() == [(1,), (4,)]
        assert connection.execute("SELECT rowid FROM chunks_fts ORDER BY rowid").fetchall() == [
            (1,),
            (4,),
        ]
        assert {
            row[0] for row in connection.execute("SELECT document_key FROM library_documents")
        } == set(document_ids.values())
        assert connection.execute("SELECT count(*) FROM library_passages").fetchone() == (2,)
        assert connection.execute("SELECT count(*) FROM library_vectors").fetchone() == (
            2 if dense else 0,
        )
    assert read_migration_id_map(root, "library")["document"] == document_ids
    before = _tree_bytes(root)
    repeated, repeated_ids = import_library(version, root, "library", dry_run=False)
    assert (repeated["written"], repeated["duplicates_removed"]) == (0, 0)
    assert repeated_ids == document_ids
    assert _tree_bytes(root) == before
    if not dense and not initialized:
        from library_search_service.storage.library import add_document

        # Service identifiers distinguish later passages even if their text is identical.
        passages = [
            {
                "chunk_id": chunk_id,
                "text": "synthetic later upload",
                "search_view": "synthetic later upload",
                "source_digest": "synthetic",
                "file_name": "synthetic.md",
                "page_index": 0,
                "page": 1,
                "page_label": "1",
                "section": None,
                "locator_kind": "page",
                "block_ids": [],
                "page_source": None,
                "alignment_score": None,
                "alignment_method": None,
                "reference_text": "",
            }
            for chunk_id in (
                "00000000-0000-4000-8000-0000000000a1",
                "00000000-0000-4000-8000-0000000000a2",
            )
        ]
        assert (
            add_document(
                registry, "library", "00000000-0000-4000-8000-0000000000aa", False, passages, []
            )
            == 2
        )
        before = _tree_bytes(root)
        repeated, _ = import_library(version, root, "library", dry_run=False)
        assert (repeated["passages"], repeated["duplicates_removed"]) == (4, 0)
        assert _tree_bytes(root) == before
    assert _tree_bytes(version) == original


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("registered", [True, False])
def test_broken_published_duplicates_are_refused_without_writes(
    tmp_path: Path, dry_run: bool, registered: bool
) -> None:
    version = _identical_export(tmp_path / "backend", dense=True)
    root = tmp_path / "service"
    root.mkdir()
    importer.shutil.copyfile(version / FULLTEXT_DATABASE, root / "library.sqlite3")
    registry = LibraryRegistry(root)
    import_vectors(version, registry, "library", dry_run=False)
    # Opening again really regenerates the discarded legacy passage identifiers.
    store = registry.open("library", create=False)
    assert store.connection.execute("SELECT count(*) FROM library_documents").fetchone()[0] == 4
    assert store.connection.execute("SELECT count(*) FROM library_passages").fetchone()[0] == 4
    store.close()
    before = _tree_bytes(root)

    with pytest.raises(
        ValueError, match="restore the service data directory from the backup and rerun"
    ):
        if registered:
            relocate_library(root, "library", dry_run=dry_run)
        else:
            import_library(version, root, "library", dry_run=dry_run)

    assert _tree_bytes(root) == before


def test_documents_a_version_gains_after_an_interrupted_import_are_converted(
    tmp_path: Path,
) -> None:
    version = _keyword_only_export(tmp_path / "backend")
    database = version / FULLTEXT_DATABASE
    with sqlite3.connect(database) as connection:
        chunks = connection.execute("SELECT * FROM chunks").fetchall()
        terms = connection.execute("SELECT rowid, * FROM chunks_fts").fetchall()
        legacy_keys = {row[0] for row in connection.execute("SELECT document_key FROM chunks")}
        connection.execute("DELETE FROM chunks")
        connection.execute("DELETE FROM chunks_fts")
    service_root = tmp_path / "service"
    process = multiprocessing.Process(
        target=_exit_before_publish, args=(str(version), str(service_root))
    )
    process.start()
    process.join(timeout=30)
    assert process.exitcode == 74
    # The version gains a document before the migration is run again.
    with sqlite3.connect(database) as connection:
        marks = ", ".join("?" * len(chunks[0]))
        connection.executemany(f"INSERT INTO chunks VALUES ({marks})", chunks)
        marks = ", ".join("?" * len(terms[0]))
        connection.executemany(
            f"INSERT INTO chunks_fts(rowid, {_fts_columns(connection)}) VALUES ({marks})", terms
        )

    preview, _ = import_library(version, service_root, "library", dry_run=True)
    result, document_ids = import_library(version, service_root, "library", dry_run=False)

    assert preview["interrupted_copy"] is True
    assert (result["documents_renumbered"], result["passages_renumbered"]) == (1, len(chunks))
    assert set(document_ids) == legacy_keys
    with sqlite3.connect(service_root / "library.sqlite3") as connection:
        keys = {row[0] for row in connection.execute("SELECT document_key FROM library_documents")}
    assert keys == set(document_ids.values())
    assert not keys & legacy_keys


def _fts_columns(connection: sqlite3.Connection) -> str:
    return ", ".join(row[1] for row in connection.execute("PRAGMA table_info(chunks_fts)"))


def test_a_log_that_appears_while_the_version_is_copied_refuses_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = _backend_export(tmp_path / "backend")
    database = version / FULLTEXT_DATABASE
    copy = importer.shutil.copyfile

    def copy_while_a_writer_starts(source, destination):
        copied = copy(source, destination)
        Path(f"{database}-journal").write_bytes(b"synthetic journal")
        return copied

    monkeypatch.setattr(importer.shutil, "copyfile", copy_while_a_writer_starts)
    service_root = tmp_path / "service"
    with pytest.raises(ValueError, match="stop the backend and run the migration again"):
        import_library(version, service_root, "library", dry_run=False)

    assert LibraryRegistry(service_root).labels() == []
    assert not any(path.name.startswith("library.sqlite3") for path in service_root.iterdir())


def test_a_dry_run_reports_a_writer_that_starts_while_it_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = _backend_export(tmp_path / "backend")
    database = version / FULLTEXT_DATABASE
    count = importer._import_vectors

    def count_while_a_writer_starts(*args, **kwargs):
        counted = count(*args, **kwargs)
        Path(f"{database}-journal").write_bytes(b"synthetic journal")
        return counted

    monkeypatch.setattr(importer, "_import_vectors", count_while_a_writer_starts)
    with pytest.raises(ValueError, match="stop the backend and run the migration again"):
        import_library(version, tmp_path / "service", "library", dry_run=True)


@pytest.mark.parametrize("documents", ["one", "none"])
def test_repeated_import_keeps_ids_the_service_gave_later_documents(
    tmp_path: Path, documents: str, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    version = _backend_export(tmp_path / "backend")
    (version / "bge_m3.numpy.manifest.json").unlink()
    with sqlite3.connect(version / FULLTEXT_DATABASE) as connection:
        # A keyword-only legacy database: no service tables yet.
        for (table,) in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'library%'"
        ).fetchall():
            connection.execute(f"DROP TABLE {table}")
        if documents == "none":
            connection.execute("DELETE FROM chunks")
            connection.execute("DELETE FROM chunks_fts")
    service_root = tmp_path / "service"
    import_library(version, service_root, "library", dry_run=False)
    uploaded = "00000000-0000-4000-8000-0000000000cd"
    add_passage(service_root, "library", uploaded, "synthetic uploaded later")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "import_library_vectors.py",
            "--version-dir",
            str(version),
            "--store-root",
            str(service_root),
            "--library-id",
            "library",
        ],
    )

    assert import_main() == 0

    report = json.loads(capsys.readouterr().out)
    assert (report["documents_renumbered"], report["passages_renumbered"]) == (0, 0)
    with sqlite3.connect(service_root / "library.sqlite3") as connection:
        keys = {row[0] for row in connection.execute("SELECT document_key FROM library_documents")}
        chunks = {row[0] for row in connection.execute("SELECT chunk_id FROM library_passages")}
    assert uploaded in keys
    assert f"stable-{uploaded}" in chunks


def _in_place_library(tmp_path: Path) -> tuple[Path, Path, set[str]]:
    version = _backend_export(tmp_path / "backend")
    service_root = tmp_path / "service"
    import_vectors(
        version,
        LibraryRegistry(service_root, {"library": version / FULLTEXT_DATABASE}),
        "library",
        dry_run=False,
    )
    with sqlite3.connect(version / FULLTEXT_DATABASE) as connection:
        keys = {row[0] for row in connection.execute("SELECT document_key FROM library_documents")}
        # Earlier releases stored each term once per passage.
        connection.execute("UPDATE chunks_fts SET search_text='synthetic'")
    return version, service_root, keys


def test_relocation_moves_an_in_place_import_without_renumbering(tmp_path: Path) -> None:
    version, service_root, keys = _in_place_library(tmp_path)
    backend_before = _tree_bytes(tmp_path / "backend")

    preview = relocate_library(service_root, "library", dry_run=True, search_terms=True)
    assert (preview["action"], preview["search_terms"]["changed"]) == ("relocate", 1)
    assert _catalog_locations(service_root) != []
    result = relocate_library(service_root, "library", dry_run=False, search_terms=True)

    assert (result["action"], result["search_terms"]["changed"]) == ("relocate", 1)
    assert _tree_bytes(tmp_path / "backend") == backend_before
    assert _catalog_locations(service_root) == []
    with sqlite3.connect(service_root / "library.sqlite3") as connection:
        assert {
            row[0] for row in connection.execute("SELECT document_key FROM library_documents")
        } == keys
    manager = VectorIndexManager(LibraryRegistry(service_root))
    manager.load_all()
    assert manager.statuses(["library"])[0].vector_state == "ready"
    assert relocate_library(service_root, "library", dry_run=False) == {
        "action": "done_before",
        "duplicates_removed": 0,
    }


def test_relocation_refuses_a_missing_or_unreachable_store(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no store for it"):
        relocate_library(tmp_path / "service", "library", dry_run=True)
    version, service_root, _ = _in_place_library(tmp_path)
    (version / FULLTEXT_DATABASE).rename(tmp_path / "moved.sqlite3")
    with pytest.raises(FileNotFoundError, match="not reachable here"):
        relocate_library(service_root, "library", dry_run=False)
    assert not (service_root / "library.sqlite3").exists()
