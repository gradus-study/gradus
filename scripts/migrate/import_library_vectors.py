"""Delete when: the vector rollback period has ended and the legacy exports are no longer needed.

The published full-text database is copied into the service data directory as the label's own
store, so the service container opens it without a mount of the backend's library tree, and the
backend's version directory is never written. Imported document and passage ids use UUIDv5 over
the library label, id kind, and old id. The service catalog keeps each label-scoped old-to-new
mapping for later reference migrations.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from library_search_service.storage.library import (  # noqa: E402
    FULLTEXT_DATABASE,
    LABEL,
    LibraryRegistry,
    LibraryStore,
    deterministic_import_id,
    legacy_chunk_id,
    read_migration_id_map,
    record_migration_id_map,
)
from library_search_service.storage.tokenizer import tokenize  # noqa: E402
from library_search_service.storage.vectors import store_vector_parameters  # noqa: E402

ARRAY_KEYS = ("codes", "ids", "parameters", "centroid")
DENSE_MANIFEST = "bge_m3.numpy.manifest.json"
SERVICE_CATALOG = "service-row-ids.sqlite3"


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
    """Validate a format-2 export and add its existing codes to one library store.

    A version without a dense export imports keyword-only, as an empty export does.
    """
    result, _document_ids, _counts = _import_vectors(version_dir, registry, label, dry_run=dry_run)
    return result


def _empty_export() -> tuple[None, np.ndarray, np.ndarray, None, None, int]:
    return None, np.zeros((0, 0), dtype=np.uint8), np.zeros(0, dtype=np.int64), None, None, 0


def _load_export(version_dir: Path) -> tuple[dict | None, np.ndarray, np.ndarray, Any, Any, int]:
    manifest_path = version_dir / DENSE_MANIFEST
    if not manifest_path.is_file():
        return _empty_export()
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
    ):
        raise ValueError("Dense export arrays do not match their manifest.")
    return manifest, codes, ids, parameters, centroid, dimensions


def _import_vectors(
    version_dir: Path, registry: LibraryRegistry, label: str, *, dry_run: bool
) -> tuple[dict[str, int | bool], dict[str, str], dict[str, int]]:
    manifest, codes, ids, parameters, centroid, dimensions = _load_export(version_dir)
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
        if manifest is not None:
            # Legacy exports bind codes to a whole snapshot, not to individual texts.
            digest = hashlib.sha256()
            for record in store.connection.execute(
                "SELECT id, document_key, source_digest, page_index, section, locator_kind, "
                "content FROM chunks ORDER BY id"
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
        document_ids = {old: new for kind, old, new in id_mappings if kind == "document"}
        counts = {"documents": len(document_updates), "passages": len(passage_updates)}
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
        for offset, internal_id in enumerate(ids):
            row = by_internal_id.get(int(internal_id))
            if row is None:
                continue
            if not int(row[5]):
                continue
            fingerprint = hashlib.sha256(str(row[4]).encode("utf-8")).hexdigest()
            if fingerprint == str(row[3]):
                matched.append((row, bytes(codes[offset])))
        if dry_run:
            return (
                {
                    "matched": len(matched),
                    "written": 0,
                    "documents_renumbered": documents_renumbered,
                    "passages_renumbered": passages_renumbered,
                    "dry_run": True,
                },
                document_ids,
                counts,
            )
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
            return (
                {
                    "matched": len(matched),
                    "written": 0,
                    "documents_renumbered": documents_renumbered,
                    "passages_renumbered": passages_renumbered,
                    "dry_run": False,
                },
                document_ids,
                counts,
            )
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
        return (
            {
                "matched": len(matched),
                "written": len(matched),
                "documents_renumbered": documents_renumbered,
                "passages_renumbered": passages_renumbered,
                "dry_run": False,
            },
            document_ids,
            counts,
        )
    finally:
        store.close()


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _copy_database(source: Path, target: Path) -> None:
    """Publish a consistent copy of ``source`` at ``target``, or nothing."""
    target.parent.mkdir(parents=True, exist_ok=True)
    # Not ``*.sqlite3``: the service never takes an unfinished copy for a label.
    partial = target.with_name(target.name + ".partial")
    partial.unlink(missing_ok=True)
    try:
        with (
            closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as reader,
            closing(sqlite3.connect(partial)) as writer,
        ):
            reader.backup(writer)
        with partial.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    _fsync_directory(target.parent)


def _forget_location(store_root: Path, label: str) -> None:
    """Drop a catalog location recorded by an earlier in-place import of ``label``."""
    catalog = store_root / SERVICE_CATALOG
    if not catalog.is_file():
        return
    with closing(sqlite3.connect(catalog, timeout=30)) as connection:
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_locations'"
        ).fetchone():
            connection.execute("DELETE FROM library_locations WHERE label=?", (label,))
            connection.commit()


def refresh_search_terms(registry: LibraryRegistry, label: str, *, dry_run: bool) -> dict[str, int]:
    """Re-tokenize every passage's full-text terms with the service tokenizer.

    Earlier releases kept each term once per passage, so BM25 saw no term frequency.
    Only rows whose terms change are rewritten, in one transaction; repeating is a no-op.
    """
    store = registry.open(label, create=False, read_only=dry_run)
    try:
        changes = [
            (terms, int(internal_id))
            for internal_id, search_view, content, current in store.connection.execute(
                """SELECT c.id, c.search_view, c.content, f.search_text
                   FROM chunks AS c JOIN chunks_fts AS f ON f.rowid=c.id ORDER BY c.id"""
            )
            if (terms := " ".join(tokenize(str(search_view or "") or str(content)))) != current
        ]
        rows = store.connection.execute("SELECT count(*) FROM chunks").fetchone()[0]
        if changes and not dry_run:
            with store.transaction() as connection:
                connection.executemany("UPDATE chunks_fts SET search_text=? WHERE rowid=?", changes)
            store.connection.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('optimize')")
        return {"rows": int(rows), "changed": len(changes)}
    finally:
        store.close()


def import_library(
    version_dir: Path,
    store_root: Path,
    label: str,
    *,
    dry_run: bool,
    search_terms: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Copy one published version into the service data directory and import it.

    Returns the counts and the old-to-new document ids. The ids are legacy paths, so callers
    must not print them. A dry run reads the copy if there is one, otherwise the backend's
    database, and writes nothing.
    """
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid library label.")
    version_dir = Path(version_dir).resolve()
    source = version_dir / FULLTEXT_DATABASE
    if not source.is_file():
        raise FileNotFoundError("The published version has no full-text database.")
    store_root = Path(store_root).resolve()
    target = store_root / f"{label}.sqlite3"
    copied_bytes = 0 if target.is_file() else source.stat().st_size
    if dry_run:
        registry = LibraryRegistry(store_root, {label: target if target.is_file() else source})
    else:
        if copied_bytes:
            _copy_database(source, target)
        _forget_location(store_root, label)
        registry = LibraryRegistry(store_root)
    try:
        result, document_ids, counts = _import_vectors(
            version_dir, registry, label, dry_run=dry_run
        )
        summary: dict[str, Any] = {**result, **counts, "copied_bytes": copied_bytes}
        if search_terms:
            summary["search_terms"] = refresh_search_terms(registry, label, dry_run=dry_run)
    except BaseException:
        if copied_bytes and not dry_run:
            # A rejected copy must not be served, nor be reused once the version is fixed.
            for path in (target, target.with_name(target.name + "-journal")):
                path.unlink(missing_ok=True)
        raise
    return summary, document_ids


def main() -> int:
    """Run the one-off import in report-only or idempotent write mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version-dir", required=True, type=Path)
    parser.add_argument("--store-root", required=True, type=Path)
    parser.add_argument("--library-id", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--refresh-search-terms",
        action="store_true",
        help="also re-tokenize the full-text terms so BM25 counts repeated terms",
    )
    args = parser.parse_args()
    if not (args.version_dir / FULLTEXT_DATABASE).is_file():
        parser.error("The published version has no full-text database.")
    result, _document_ids = import_library(
        args.version_dir,
        args.store_root,
        args.library_id,
        dry_run=args.dry_run,
        search_terms=args.refresh_search_terms,
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
