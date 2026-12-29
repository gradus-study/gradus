"""Delete when: the vector rollback period has ended and the legacy exports are no longer needed.

Imported document and passage ids use UUIDv5 over the library label, id kind, and old id.
The service catalog keeps each label-scoped old-to-new mapping for later reference migrations.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from library_search_service.storage.library import (  # noqa: E402
    FULLTEXT_DATABASE,
    LibraryRegistry,
    LibraryStore,
    deterministic_import_id,
    legacy_chunk_id,
    read_migration_id_map,
    record_migration_id_map,
)
from library_search_service.storage.vectors import store_vector_parameters  # noqa: E402

ARRAY_KEYS = ("codes", "ids", "parameters", "centroid")


def _import_id_plan(
    registry: LibraryRegistry,
    label: str,
    store: LibraryStore,
    *,
    legacy_vector_documents: set[str],
    had_document_settings: bool,
) -> tuple[
    list[tuple[str, str, int]],
    list[tuple[int, str, str, str, str]],
    list[tuple[str, str, str]],
]:
    stored_map = read_migration_id_map(registry.root, label)
    reverse = {
        kind: {new_id: old_id for old_id, new_id in values.items()}
        for kind, values in stored_map.items()
    }
    document_updates: list[tuple[str, str, int]] = []
    mappings: list[tuple[str, str, str]] = []
    has_documents = store.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_documents'"
    ).fetchone()
    document_rows = (
        store.connection.execute(
            "SELECT document_key, vector_enabled FROM library_documents ORDER BY document_key"
        )
        if has_documents
        else store.connection.execute(
            "SELECT DISTINCT document_key, 1 FROM chunks ORDER BY document_key"
        )
    )
    for current_id, vector_enabled in document_rows:
        current_id = str(current_id)
        if not had_document_settings:
            vector_enabled = int(current_id in legacy_vector_documents)
        old_id = reverse["document"].get(current_id, current_id)
        new_id = stored_map["document"].get(old_id) or deterministic_import_id(
            label, "document", old_id
        )
        document_updates.append((current_id, new_id, int(vector_enabled)))
        mappings.append(("document", old_id, new_id))
    document_map = {current: new for current, new, _ in document_updates}

    passage_updates: list[tuple[int, str, str, str, str]] = []
    has_passages = store.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_passages'"
    ).fetchone()
    passage_rows = (
        store.connection.execute(
            """SELECT internal_chunk_id, chunk_id, document_key FROM library_passages
               ORDER BY internal_chunk_id"""
        )
        if has_passages
        else (
            (
                internal_id,
                legacy_chunk_id(document, locator, page_index, section, content),
                document,
            )
            for internal_id, document, locator, page_index, section, content in store.connection.execute(
                """SELECT id, document_key, locator_kind, page_index, section, content
                   FROM chunks ORDER BY id"""
            )
        )
    )
    for internal_id, current_chunk_id, current_document_id in passage_rows:
        current_chunk_id = str(current_chunk_id)
        old_chunk_id = reverse["passage"].get(current_chunk_id, current_chunk_id)
        new_chunk_id = stored_map["passage"].get(old_chunk_id) or deterministic_import_id(
            label, "passage", old_chunk_id
        )
        current_document_id = str(current_document_id)
        new_document_id = document_map[current_document_id]
        passage_updates.append(
            (
                int(internal_id),
                current_chunk_id,
                new_chunk_id,
                current_document_id,
                new_document_id,
            )
        )
        mappings.append(("passage", old_chunk_id, new_chunk_id))
    return document_updates, passage_updates, mappings


def _apply_import_id_plan(
    store: LibraryStore,
    document_updates: list[tuple[str, str, int]],
    passage_updates: list[tuple[int, str, str, str, str]],
) -> None:
    with store.transaction() as connection:
        for current_id, new_id, vector_enabled in document_updates:
            if current_id == new_id:
                continue
            collision = connection.execute(
                "SELECT vector_enabled FROM library_documents WHERE document_key=?", (new_id,)
            ).fetchone()
            if collision is not None:
                raise ValueError("A deterministic document id already belongs to another record.")
            connection.execute(
                "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, ?)",
                (new_id, vector_enabled),
            )
        for (
            internal_id,
            old_chunk_id,
            new_chunk_id,
            old_document_id,
            new_document_id,
        ) in passage_updates:
            if old_chunk_id == new_chunk_id and old_document_id == new_document_id:
                continue
            row_id = connection.execute(
                "SELECT row_id FROM library_passages WHERE internal_chunk_id=?", (internal_id,)
            ).fetchone()[0]
            connection.execute(
                """UPDATE library_passages
                   SET chunk_id=?, document_key=? WHERE internal_chunk_id=?""",
                (new_chunk_id, new_document_id, internal_id),
            )
            connection.execute(
                "UPDATE library_vectors SET chunk_id=? WHERE row_id=?",
                (new_chunk_id, row_id),
            )
        for current_id, new_id, _vector_enabled in document_updates:
            if current_id != new_id:
                connection.execute(
                    "DELETE FROM library_documents WHERE document_key=?", (current_id,)
                )


def import_vectors(
    version_dir: Path, registry: LibraryRegistry, label: str, *, dry_run: bool
) -> dict[str, int | bool]:
    """Validate a format-2 export and add its existing codes to one library store."""
    manifest_path = version_dir / "bge_m3.numpy.manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        manifest.get("format") != 2
        or manifest.get("quantizer") != "QT_8bit"
        or manifest.get("by_residual") is not True
    ):
        raise ValueError("Unsupported dense export.")
    names = [manifest.get(key) for key in ARRAY_KEYS]
    if any(not isinstance(name, str) or Path(name).name != name for name in names):
        raise ValueError("Invalid array filename in manifest.")
    codes, ids, parameters, centroid = (
        np.load(version_dir / name, mmap_mode="r", allow_pickle=False) for name in names
    )
    dimensions = int(manifest["dimensions"])
    count = int(manifest["count"])
    order_name = manifest.get("list_order")
    if order_name is not None and (
        not isinstance(order_name, str) or Path(order_name).name != order_name
    ):
        raise ValueError("Invalid array filename in manifest.")
    order = (
        np.load(version_dir / order_name, allow_pickle=False)
        if order_name is not None
        else np.arange(count, dtype=np.int64)
    )
    if (
        codes.shape != (count, dimensions)
        or codes.dtype != np.uint8
        or ids.shape != (count,)
        or ids.dtype != np.int64
        or parameters.shape != (2, dimensions)
        or parameters.dtype != np.float32
        or centroid.shape != (dimensions,)
        or centroid.dtype != np.float32
        or not np.isfinite(parameters).all()
        or not np.isfinite(centroid).all()
        or np.any(parameters[1] < 0)
        or (len(ids) > 1 and np.any(ids[1:] <= ids[:-1]))
        or not isinstance(manifest.get("model"), str)
        or order.dtype != np.int64
        or order.shape != (count,)
        or not np.array_equal(np.sort(order), np.arange(count))
    ):
        raise ValueError("Dense export arrays do not match their manifest.")
    registry._load_locations(recover=False)
    database_path = registry._locations.get(label, registry.root / f"{label}.sqlite3")
    with closing(sqlite3.connect(f"{database_path.as_uri()}?mode=ro", uri=True)) as connection:
        had_document_settings = (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_documents'"
            ).fetchone()
            is not None
        )
    store = registry.open(label, create=False, read_only=dry_run)
    try:
        # Legacy exports bind codes to a whole snapshot, not to individual texts.
        digest = hashlib.sha256()
        for record in store.connection.execute(
            "SELECT id, document_key, source_digest, page_index, section, locator_kind, content "
            "FROM chunks ORDER BY id"
        ):
            digest.update(json.dumps(list(record)).encode())
            digest.update(b"\n")
        if manifest.get("fingerprint") != digest.hexdigest():
            raise ValueError("Dense export fingerprint does not match the full-text snapshot.")
        legacy_vector_documents: set[str] = set()
        if not had_document_settings and len(ids):
            exported_ids = {int(internal_id) for internal_id in ids}
            legacy_vector_documents = {
                str(document_key)
                for internal_id, document_key in store.connection.execute(
                    "SELECT id, document_key FROM chunks ORDER BY id"
                )
                if int(internal_id) in exported_ids
            }
        document_updates, passage_updates, id_mappings = _import_id_plan(
            registry,
            label,
            store,
            legacy_vector_documents=legacy_vector_documents,
            had_document_settings=had_document_settings,
        )
        documents_renumbered = sum(old != new for old, new, _enabled in document_updates)
        passages_renumbered = sum(old != new for _, old, new, _, _ in passage_updates)
        if not dry_run:
            record_migration_id_map(registry.root, label, id_mappings)
            _apply_import_id_plan(store, document_updates, passage_updates)
        has_mapping = store.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_passages'"
        ).fetchone()
        if has_mapping:
            rows = store.connection.execute(
                """SELECT m.internal_chunk_id, m.chunk_id, m.row_id, m.content_fingerprint,
                          c.content, d.vector_enabled
                   FROM library_passages AS m
                   JOIN chunks AS c ON c.id=m.internal_chunk_id
                   JOIN library_documents AS d ON d.document_key=m.document_key
                   ORDER BY m.internal_chunk_id"""
            ).fetchall()
        else:
            rows = [
                (
                    internal_id,
                    legacy_chunk_id(document_key, locator, page_index, section, content),
                    None,
                    hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    content,
                    1,
                )
                for internal_id, document_key, locator, page_index, section, content in (
                    store.connection.execute(
                        """SELECT id, document_key, locator_kind, page_index, section, content
                           FROM chunks ORDER BY id"""
                    )
                )
            ]
        by_internal_id = {int(row[0]): row for row in rows}
        matched: list[tuple[object, bytes]] = []
        rank = np.argsort(order)
        positions: dict[str, int] = {}
        for offset, internal_id in enumerate(ids):
            row = by_internal_id.get(int(internal_id))
            if row is None:
                continue
            if not int(row[5]):
                continue
            fingerprint = hashlib.sha256(str(row[4]).encode("utf-8")).hexdigest()
            if fingerprint == str(row[3]):
                matched.append((row, bytes(codes[offset])))
                positions[str(row[1])] = int(rank[offset])
        if dry_run:
            return {
                "matched": len(matched),
                "written": 0,
                "documents_renumbered": documents_renumbered,
                "passages_renumbered": passages_renumbered,
                "dry_run": True,
            }
        existing = store.connection.execute("SELECT count(*) FROM library_vectors").fetchone()[0]
        if existing:
            stored = {
                (str(row[0]), str(row[1]), bytes(row[2]))
                for row in store.connection.execute(
                    "SELECT chunk_id, content_fingerprint, code FROM library_vectors"
                )
            }
            proposed = {(str(row[1]), str(row[3]), code) for row, code in matched}
            if stored != proposed:
                raise ValueError("The library already has different vector rows.")
            stored_order = {
                str(row[0]): int(row[1])
                for row in store.connection.execute(
                    "SELECT v.chunk_id, o.position FROM library_vectors AS v "
                    "JOIN library_vector_order AS o ON o.row_id=v.row_id"
                )
            }
            if stored_order != positions:
                raise ValueError("The library already has a different vector scan order.")
            metadata = store.connection.execute(
                "SELECT dimensions, model_id, centroid, minima, ranges "
                "FROM library_vector_parameters WHERE singleton=1"
            ).fetchone()
            expected = (
                dimensions,
                str(manifest["model"]),
                centroid.tobytes(),
                parameters[0].tobytes(),
                parameters[1].tobytes(),
            )
            if metadata is None or tuple(metadata) != expected:
                raise ValueError("The library already has different vector parameters.")
            return {
                "matched": len(matched),
                "written": 0,
                "documents_renumbered": documents_renumbered,
                "passages_renumbered": passages_renumbered,
                "dry_run": False,
            }
        if matched:
            with store.transaction() as connection:
                store_vector_parameters(
                    connection, dimensions, str(manifest["model"]), centroid, parameters
                )
                for row, code in matched:
                    connection.execute(
                        """INSERT INTO library_vectors(row_id, chunk_id, content_fingerprint, code)
                           VALUES (?, ?, ?, ?)""",
                        (int(row[2]), str(row[1]), str(row[3]), code),
                    )
                    connection.execute(
                        "UPDATE library_passages SET vector_pending=0 WHERE row_id=?",
                        (int(row[2]),),
                    )
                    connection.execute(
                        "INSERT INTO library_vector_order VALUES (?, ?)",
                        (int(row[2]), positions[str(row[1])]),
                    )
        return {
            "matched": len(matched),
            "written": len(matched),
            "documents_renumbered": documents_renumbered,
            "passages_renumbered": passages_renumbered,
            "dry_run": False,
        }
    finally:
        store.close()


def main() -> int:
    """Run the one-off import in report-only or idempotent write mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version-dir", required=True, type=Path)
    parser.add_argument("--store-root", required=True, type=Path)
    parser.add_argument("--library-id", required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    version_dir = args.version_dir.resolve()
    database_path = version_dir / FULLTEXT_DATABASE
    if not database_path.is_file():
        parser.error("The published version has no full-text database.")
    registry = LibraryRegistry(args.store_root, {args.library_id: database_path})
    result = import_vectors(
        version_dir,
        registry,
        args.library_id,
        dry_run=args.dry_run,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
