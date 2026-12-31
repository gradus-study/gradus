"""Delete when: the vector rollback period has ended and the legacy exports are no longer needed.

The published full-text database is copied into the service data directory as the label's own
store, so the service container opens it without a mount of the backend's library tree, and the
backend's version directory is never written. Imported document and passage ids use UUIDv5 over
the library label, id kind, and old id. The service catalog keeps each label-scoped old-to-new
mapping for later reference migrations.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from library_search_service.storage.library import (  # noqa: E402
    FULLTEXT_DATABASE,
    FULLTEXT_SCHEMA_VERSION,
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
DISTINCT_CHUNKS = """SELECT min(id) FROM chunks
    GROUP BY document_key, locator_kind, page_index, section, content"""
BROKEN_DUPLICATES = (
    "The published store contains duplicate legacy passages; "
    "restore the service data directory from the backup and rerun."
)


def _import_id_plan(
    registry: LibraryRegistry,
    label: str,
    store: LibraryStore,
    *,
    legacy_vector_documents: set[str],
    had_document_settings: bool,
    excluded_ids: set[int] | None = None,
) -> tuple[
    list[tuple[str, str, int]],
    list[tuple[int, str, str, str, str]],
    list[tuple[str, str, str]],
]:
    stored_map = read_migration_id_map(registry.root, label)
    imported = was_imported(registry.root, label)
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
        if _added_after_import(imported, current_id, stored_map["document"], reverse["document"]):
            # The service numbered it; it has no legacy id to map.
            document_updates.append((current_id, current_id, int(vector_enabled)))
            continue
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
        if excluded_ids and int(internal_id) in excluded_ids:
            continue
        current_chunk_id = str(current_chunk_id)
        current_document_id = str(current_document_id)
        if _added_after_import(
            imported, current_chunk_id, stored_map["passage"], reverse["passage"]
        ):
            passage_updates.append(
                (
                    int(internal_id),
                    current_chunk_id,
                    current_chunk_id,
                    current_document_id,
                    document_map[current_document_id],
                )
            )
            continue
        old_chunk_id = reverse["passage"].get(current_chunk_id, current_chunk_id)
        new_chunk_id = stored_map["passage"].get(old_chunk_id) or deterministic_import_id(
            label, "passage", old_chunk_id
        )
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


def _added_after_import(
    imported: bool, current_id: str, forward: dict[str, str], reverse: dict[str, str]
) -> bool:
    """Whether an id is the service's own: the label was imported and the id is unmapped.

    The first import records the whole map before it renumbers anything, so once a label was
    imported every legacy id is in its map, and an unmapped id came from a later write.
    """
    return (imported or bool(forward)) and current_id not in forward and current_id not in reverse


IMPORTED_TABLE = "library_import_done"


def was_imported(store_root: Path, label: str) -> bool:
    """Whether an import of ``label`` finished, even one that had no documents to map."""
    catalog = Path(store_root) / SERVICE_CATALOG
    if not catalog.is_file():
        return False
    with closing(sqlite3.connect(f"{catalog.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (IMPORTED_TABLE,)
        ).fetchone():
            return False
        return (
            connection.execute(
                f"SELECT 1 FROM {IMPORTED_TABLE} WHERE library_label=?", (label,)
            ).fetchone()
            is not None
        )


def _mark_imported(store_root: Path, label: str) -> None:
    """Record a finished import of ``label``; only call it once the store is served."""
    with closing(sqlite3.connect(Path(store_root) / SERVICE_CATALOG, timeout=30)) as connection:
        connection.execute(
            f"CREATE TABLE IF NOT EXISTS {IMPORTED_TABLE} (library_label TEXT PRIMARY KEY)"
        )
        connection.execute(
            f"INSERT INTO {IMPORTED_TABLE} VALUES (?) ON CONFLICT DO NOTHING", (label,)
        )
        connection.commit()


def _unmark_imported(store_root: Path, label: str) -> None:
    """Drop the record of a finished import whose store was never published."""
    catalog = Path(store_root) / SERVICE_CATALOG
    if not catalog.is_file():
        return
    with closing(sqlite3.connect(catalog, timeout=30)) as connection:
        if connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (IMPORTED_TABLE,)
        ).fetchone():
            connection.execute(f"DELETE FROM {IMPORTED_TABLE} WHERE library_label=?", (label,))
            connection.commit()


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
    if not dry_run:
        _mark_imported(registry.root, label)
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
    version_dir: Path,
    registry: LibraryRegistry,
    label: str,
    *,
    dry_run: bool,
    deduplicate: bool = False,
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
        excluded_ids = (
            {
                int(row[0])
                for row in connection.execute(
                    f"SELECT id FROM chunks WHERE id NOT IN ({DISTINCT_CHUNKS})"
                )
            }
            if deduplicate and not was_imported(registry.root, label)
            else set()
        )
        if manifest is not None:
            digest = _snapshot_fingerprint(connection)
            if manifest.get("fingerprint") != digest:
                # A finished copy has fewer rows, but must still match the original export.
                source_matches = False
                if deduplicate:
                    with _readable(version_dir / FULLTEXT_DATABASE) as source:
                        with closing(
                            sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
                        ) as original:
                            source_matches = (
                                _snapshot_fingerprint(original) == manifest.get("fingerprint")
                                and _snapshot_fingerprint(original, distinct=True) == digest
                            )
                if not source_matches:
                    raise ValueError(
                        "Dense export fingerprint does not match the full-text snapshot."
                    )
    if excluded_ids and not dry_run:
        _delete_duplicate_chunks(database_path, excluded_ids)
    store = registry.open(label, create=False, read_only=dry_run)
    try:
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
            excluded_ids=excluded_ids,
        )
        documents_renumbered = sum(old != new for old, new, _enabled in document_updates)
        passages_renumbered = sum(old != new for _, old, new, _, _ in passage_updates)
        document_ids = {old: new for kind, old, new in id_mappings if kind == "document"}
        counts = {"documents": len(document_updates), "passages": len(passage_updates)}
        if deduplicate:
            counts["duplicates_removed"] = len(excluded_ids)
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
        by_internal_id = {int(row[0]): row for row in rows if int(row[0]) not in excluded_ids}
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


def _snapshot_fingerprint(connection: sqlite3.Connection, *, distinct: bool = False) -> str:
    digest = hashlib.sha256()
    where = f"WHERE id IN ({DISTINCT_CHUNKS})" if distinct else ""
    for record in connection.execute(
        "SELECT id, document_key, source_digest, page_index, section, locator_kind, "
        f"content FROM chunks {where} ORDER BY id"
    ):
        digest.update(json.dumps(list(record)).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _delete_duplicate_chunks(database: Path, internal_ids: set[int]) -> None:
    """Remove redundant source rows and their indexes before schema initialization."""
    with closing(sqlite3.connect(database)) as connection, connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        for internal_id in sorted(internal_ids):
            if "library_passages" in tables:
                connection.execute(
                    "DELETE FROM library_vectors WHERE chunk_id IN "
                    "(SELECT chunk_id FROM library_passages WHERE internal_chunk_id=?)",
                    (internal_id,),
                )
                connection.execute(
                    "DELETE FROM library_passages WHERE internal_chunk_id=?", (internal_id,)
                )
            connection.execute("DELETE FROM chunks_fts WHERE rowid=?", (internal_id,))
            connection.execute("DELETE FROM chunks WHERE id=?", (internal_id,))


def _reject_published_duplicates(database: Path, root: Path, label: str) -> None:
    """Do not guess which rows in a published store belong to later service writes."""
    legacy_documents = read_migration_id_map(root, label)["document"]
    if not legacy_documents:
        return
    with _readable(database) as readable:
        with closing(sqlite3.connect(f"{readable.as_uri()}?mode=ro", uri=True)) as connection:
            if any(
                str(row[0]) in legacy_documents
                for row in connection.execute(
                    f"SELECT DISTINCT document_key FROM chunks WHERE id NOT IN ({DISTINCT_CHUNKS})"
                )
            ):
                raise ValueError(BROKEN_DUPLICATES)


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


LOG_SUFFIXES = ("-wal", "-journal")


def _logs(database: Path) -> list[str]:
    """Suffixes of non-empty write-ahead or rollback logs beside ``database``."""
    return [
        suffix
        for suffix in LOG_SUFFIXES
        if (log := Path(f"{database}{suffix}")).is_file() and log.stat().st_size
    ]


def _wal_mode(database: Path) -> bool:
    with database.open("rb") as stream:
        header = stream.read(20)
    return len(header) == 20 and header[18] == 2


WRITTEN_DURING_COPY = (
    "The full-text database or its logs changed while it was read; "
    "stop the backend and run the migration again."
)


def _stamp(files: list[Path]) -> list[tuple[int, int] | None]:
    """Size and modification time of each file, ``None`` for one that is gone."""
    stamps: list[tuple[int, int] | None] = []
    for path in files:
        try:
            status = path.stat()
        except FileNotFoundError:
            stamps.append(None)
        else:
            stamps.append((status.st_size, status.st_mtime_ns))
    return stamps


def _needs_snapshot(database: Path) -> bool:
    """Whether reading ``database`` in place could miss a log, or write ``-wal``/``-shm``."""
    return bool(_logs(database)) or _wal_mode(database)


def _snapshot(source: Path, staged: Path) -> None:
    """Copy ``source`` with its logs byte for byte, then let SQLite apply them to the copy.

    The source is only read, so a read-only mount is enough. A WAL is checkpointed into the
    copy and a hot rollback journal is rolled back there; the copy ends in rollback-journal
    mode with no logs beside it.
    """
    _discard(staged)
    staged.parent.mkdir(parents=True, exist_ok=True)
    logs = _logs(source)
    files = [Path(f"{source}{suffix}") for suffix in ("", *logs)]
    before = _stamp(files)
    for path in files:
        shutil.copyfile(path, f"{staged}{path.name.removeprefix(source.name)}")
    if _logs(source) != logs or _stamp(files) != before:
        _discard(staged)
        raise ValueError(WRITTEN_DURING_COPY)
    with closing(sqlite3.connect(staged, timeout=30)) as connection:
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        mode = connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        if str(mode).lower() != "delete":
            raise sqlite3.DatabaseError(  # pragma: no cover -- SQLite refused rollback mode.
                "The copied full-text database cannot leave WAL mode."
            )
    for suffix in ("-wal", "-shm"):
        Path(f"{staged}{suffix}").unlink(missing_ok=True)


def _discard(database: Path) -> None:
    for suffix in ("", "-wal", "-shm", "-journal"):
        Path(f"{database}{suffix}").unlink(missing_ok=True)


def _publish(staged: Path, target: Path) -> None:
    """Make a finished copy visible to the service under its label, atomically."""
    with staged.open("rb") as stream:
        os.fsync(stream.fileno())
    os.replace(staged, target)
    _fsync_directory(target.parent)


class _OneStoreRegistry(LibraryRegistry):
    """Open one label at a chosen file without recording that file in the service catalog.

    The service only loads ``LABEL.sqlite3`` files and catalog locations, so a staged copy
    opened through this registry stays invisible to it until it is published.
    """

    def __init__(self, root: Path, label: str, path: Path) -> None:
        super().__init__(root)
        self._label, self._path = label, Path(path).resolve()
        self._locations[label] = self._path

    def open(self, label: str, *, create: bool = True, read_only: bool = False) -> LibraryStore:
        if label != self._label:
            raise ValueError("This registry opens one library only.")
        return LibraryStore._open_path(
            self.root, label, self._path, create=create, read_only=read_only
        )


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


def _recorded_location(store_root: Path, label: str) -> Path | None:
    catalog = store_root / SERVICE_CATALOG
    if not catalog.is_file():
        return None
    with closing(sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True)) as connection:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_locations'"
        ).fetchone():
            return None
        row = connection.execute(
            "SELECT path FROM library_locations WHERE label=?", (label,)
        ).fetchone()
    return None if row is None else Path(row[0])


@contextmanager
def _readable(database: Path) -> Iterator[Path]:
    """A path a dry run can read without writing beside ``database`` or missing a log.

    A database in rollback-journal mode with no log is read in place; any other is
    snapshotted into a temporary directory outside both data directories first.
    """
    if not _needs_snapshot(database):
        before = _stamp([database])
        yield database
        # A writer that started meanwhile leaves a log or a new stamp; the counts may be off.
        if _logs(database) or _stamp([database]) != before:
            raise ValueError(WRITTEN_DURING_COPY)
        return
    with tempfile.TemporaryDirectory(prefix="library-import-") as directory:
        snapshot = Path(directory) / database.name
        _snapshot(database, snapshot)
        yield snapshot


def import_library(
    version_dir: Path,
    store_root: Path,
    label: str,
    *,
    dry_run: bool,
    search_terms: bool = False,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Copy one published version into the service data directory and import it.

    The import runs on a staged copy the service does not load; only a finished copy is
    renamed to ``LABEL.sqlite3``. An existing copy is imported in place, which only repeats
    a finished import. Returns the counts and the old-to-new document ids. The ids are legacy
    paths, so callers must not print them. A dry run writes nothing in either data directory.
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
    # Not ``*.sqlite3``: the service never takes a staged copy for a label.
    staged = target.with_name(target.name + ".partial")
    interrupted = not target.is_file() and staged.exists()

    def run(registry: LibraryRegistry) -> tuple[dict[str, Any], dict[str, str]]:
        result, document_ids, counts = _import_vectors(
            version_dir, registry, label, dry_run=dry_run, deduplicate=True
        )
        summary: dict[str, Any] = {
            **result,
            **counts,
            "copied_bytes": copied_bytes,
            # Non-empty logs mean the backend stopped uncleanly or is still writing.
            "source_logs": _logs(source),
            "interrupted_copy": interrupted,
        }
        if search_terms:
            summary["search_terms"] = refresh_search_terms(registry, label, dry_run=dry_run)
        return summary, document_ids

    if target.is_file():
        _reject_published_duplicates(target, store_root, label)
    if dry_run:
        with _readable(target if target.is_file() else source) as readable:
            return run(_OneStoreRegistry(store_root, label, readable))
    if target.is_file():
        _forget_location(store_root, label)
        outcome = run(_OneStoreRegistry(store_root, label, target))
        _mark_imported(store_root, label)
        return outcome
    # A copy left by an interrupted run is never resumed: it is discarded and made again
    # from the version as it is now, with no record that an import of it finished.
    _unmark_imported(store_root, label)
    try:
        _snapshot(source, staged)
        outcome = run(_OneStoreRegistry(store_root, label, staged))
    except BaseException:
        # A rejected copy must not be served, nor be reused once the version is fixed.
        _discard(staged)
        _unmark_imported(store_root, label)
        raise
    _publish(staged, target)
    _mark_imported(store_root, label)
    _forget_location(store_root, label)
    return outcome


def relocate_library(
    store_root: Path, label: str, *, dry_run: bool, search_terms: bool = False
) -> dict[str, Any]:
    """Bring a library an earlier run finished into the service data directory.

    An earlier in-place import left the store at a catalog location; it is copied as it is,
    without importing its ids again. A library with neither a copy nor a location fails.
    """
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid library label.")
    store_root = Path(store_root).resolve()
    target = store_root / f"{label}.sqlite3"
    location = _recorded_location(store_root, label)
    if target.is_file():
        result: dict[str, Any] = {
            "action": "done_before" if location is None else "forget_location"
        }
        readable_path = target
    elif location is None:
        raise ValueError(
            "metadata.json registers the library, but the service has no store for it."
        )
    elif not location.is_file():
        raise FileNotFoundError(
            "The store an earlier in-place import recorded is not reachable here; "
            "mount it at the recorded path."
        )
    else:
        result = {"action": "relocate", "copied_bytes": location.stat().st_size}
        readable_path = location
    _reject_published_duplicates(readable_path, store_root, label)
    result["duplicates_removed"] = 0
    if dry_run:
        if search_terms:
            with _readable(readable_path) as readable:
                result["search_terms"] = refresh_search_terms(
                    _OneStoreRegistry(store_root, label, readable), label, dry_run=True
                )
        return result
    if result["action"] == "relocate":
        staged = target.with_name(target.name + ".partial")
        try:
            _snapshot(location, staged)
            with closing(sqlite3.connect(f"{staged.as_uri()}?mode=ro", uri=True)) as connection:
                imported = connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_passages'"
                ).fetchone()
            if not imported:
                raise ValueError("The recorded store was never imported; it is not moved.")
        except BaseException:
            _discard(staged)
            raise
        _publish(staged, target)
    _forget_location(store_root, label)
    if search_terms:
        result["search_terms"] = refresh_search_terms(
            _OneStoreRegistry(store_root, label, target), label, dry_run=False
        )
    return result


def _export_snapshot(paths: list[Path]) -> list[dict[str, Any]]:
    """Fingerprint the offline source, target and catalog without creating sidecars."""
    snapshots = []
    for role, path in zip(("source", "target", "catalog"), paths, strict=True):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Unsupported export input.")
        if role == "source":
            if _logs(path):
                raise ValueError("Export requires offline inputs without pending journals.")
        elif _wal_mode(path):
            raise ValueError("Unsupported export input.")
        elif any(Path(f"{path}{suffix}").exists() for suffix in ("-wal", "-shm", "-journal")):
            raise ValueError("Export requires offline inputs without journals.")
        before = path.stat()
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        after = path.stat()
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if tuple(getattr(before, f) for f in fields) != tuple(getattr(after, f) for f in fields):
            raise ValueError("Export input changed.")
        snapshots.append(
            {"sha256": digest.hexdigest(), "identity": tuple(getattr(after, f) for f in fields)}
        )
    return snapshots


@contextmanager
def _export_database(path: Path) -> Iterator[sqlite3.Connection]:
    # Offline files were checked for pending journals. Immutable prevents sidecars.
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as connection:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Invalid export database.")
        yield connection


def _verified_export_rows(
    source: sqlite3.Connection, target: sqlite3.Connection, catalog: sqlite3.Connection, label: str
) -> tuple[list[dict[str, str]], int]:
    source_version = source.execute("PRAGMA user_version").fetchone()[0]
    if source_version not in (0, FULLTEXT_SCHEMA_VERSION):
        raise ValueError("Unsupported source schema.")
    # The importer preserves an existing full-text database's user_version.
    if target.execute("PRAGMA user_version").fetchone()[0] != source_version:
        raise ValueError("Unsupported target schema.")
    if catalog.execute("PRAGMA user_version").fetchone()[0] != 0:
        raise ValueError("Unsupported catalog schema.")
    if catalog.execute(
        f"SELECT library_label FROM {IMPORTED_TABLE} WHERE library_label=?", (label,)
    ).fetchall() != [(label,)]:
        raise ValueError("Import is not complete.")
    tables = {r[0] for r in catalog.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if (
        "library_locations" in tables
        and catalog.execute("SELECT 1 FROM library_locations WHERE label=?", (label,)).fetchone()
    ):
        raise ValueError("Export requires a published service copy.")
    if "move_targets" in tables and catalog.execute("SELECT 1 FROM move_targets").fetchone():
        raise ValueError("Unresolved service move.")
    mappings: dict[str, dict[str, str]] = {"document": {}, "passage": {}}
    seen_new: set[tuple[str, str]] = set()
    for library, kind, old, new in catalog.execute(
        "SELECT library_label, entity_kind, old_id, new_id FROM library_id_map"
    ):
        if kind not in mappings or not all(isinstance(v, str) and v for v in (library, old, new)):
            raise ValueError("Invalid persisted mapping.")
        if (kind, new) in seen_new:
            raise ValueError("Ambiguous persisted mapping.")
        seen_new.add((kind, new))
        if library == label:
            if old in mappings[kind]:
                raise ValueError("Ambiguous persisted mapping.")
            mappings[kind][old] = new
    source_tables = {
        r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    document_rows = [
        r[0]
        for r in source.execute(
            "SELECT document_key FROM library_documents"
            if "library_documents" in source_tables
            else "SELECT DISTINCT document_key FROM chunks"
        )
    ]
    documents = set(document_rows)
    if len(documents) != len(document_rows):
        raise ValueError("Ambiguous source documents.")
    if documents != set(mappings["document"]):
        raise ValueError("Incomplete document mapping.")
    target_documents = [r[0] for r in target.execute("SELECT document_key FROM library_documents")]
    if len(set(target_documents)) != len(target_documents) or set(target_documents) != set(
        mappings["document"].values()
    ):
        raise ValueError("Target documents do not match.")
    columns = "id, document_key, locator_kind, page_index, section, content"
    retained = f"WHERE id IN ({DISTINCT_CHUNKS})"
    original = source.execute(f"SELECT {columns} FROM chunks {retained} ORDER BY id").fetchall()
    documents_with_passages = {row[1] for row in original}
    if documents - documents_with_passages:
        raise ValueError("A document mapping has no passage ownership evidence.")
    source_columns = [
        '"' + row[1].replace('"', '""') + '"' for row in source.execute("PRAGMA table_info(chunks)")
    ]
    all_columns = ", ".join(source_columns)
    if (
        source.execute(f"SELECT {all_columns} FROM chunks {retained} ORDER BY id").fetchall()
        != target.execute(f"SELECT {all_columns} FROM chunks ORDER BY id").fetchall()
    ):
        raise ValueError("Source and target passages differ.")
    persisted = (
        {
            internal: (chunk, document, fingerprint)
            for internal, chunk, document, fingerprint in source.execute(
                "SELECT internal_chunk_id, chunk_id, document_key, content_fingerprint "
                "FROM library_passages"
            )
        }
        if "library_passages" in source_tables
        else None
    )
    if (
        persisted is not None
        and len(persisted) != source.execute("SELECT count(*) FROM library_passages").fetchone()[0]
    ):
        raise ValueError("Ambiguous source passages.")
    if persisted is not None:
        discarded = {
            row[0]
            for row in source.execute(f"SELECT id FROM chunks WHERE id NOT IN ({DISTINCT_CHUNKS})")
        }
        # Import removes metadata for discarded chunks, but not unrelated passage rows.
        persisted = {
            internal: row for internal, row in persisted.items() if internal not in discarded
        }
    expected = {}
    old_ids: set[str] = set()
    for internal, document, locator, page, section, content in original:
        if not isinstance(internal, int) or not isinstance(content, str):
            raise ValueError("Invalid source passage.")
        fingerprint = hashlib.sha256(content.encode("utf-8")).hexdigest()
        old = (
            persisted.get(internal, (None,))[0]
            if persisted is not None
            else legacy_chunk_id(document, locator, page, section, content)
        )
        if (
            not isinstance(old, str)
            or not old
            or old in old_ids
            or document not in mappings["document"]
        ):
            raise ValueError("Ambiguous source passage.")
        if persisted is not None and persisted[internal] != (old, document, fingerprint):
            raise ValueError("Source passage metadata differs.")
        old_ids.add(old)
        if old not in mappings["passage"]:
            raise ValueError("Incomplete passage mapping.")
        expected[internal] = (
            mappings["passage"][old],
            mappings["document"][document],
            fingerprint,
        )
    if (
        len(expected) != len(original)
        or set(mappings["passage"]) != old_ids
        or (persisted is not None and set(persisted) != set(expected))
    ):
        raise ValueError("Source passage mapping differs.")
    actual = {
        internal: (chunk, document, fingerprint)
        for internal, chunk, document, fingerprint in target.execute(
            "SELECT internal_chunk_id, chunk_id, document_key, content_fingerprint "
            "FROM library_passages"
        )
    }
    if (
        actual != expected
        or len(actual) != target.execute("SELECT count(*) FROM library_passages").fetchone()[0]
    ):
        raise ValueError("Target passage mapping differs.")
    return [
        {"entity_kind": kind, "old_id": old, "new_id": new}
        for kind, values in mappings.items()
        for old, new in sorted(values.items())
    ], source_version


def export_id_map(version_dir: Path, store_root: Path, label: str, output: Path) -> None:
    """Export a private verified mapping; never initialize, repair or renumber a store.

    All writers must be stopped. Unsupported or unverifiable states fail closed.
    The output is published without replacement, with owner-only permissions.
    """
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid library label.")
    version_dir, store_root = version_dir.resolve(), store_root.resolve()
    output = output.absolute()
    parent = output.parent.resolve(strict=True)
    if any(parent.is_relative_to(root) for root in (version_dir, store_root)):
        raise ValueError("Output must be outside input directories.")
    output = parent / output.name
    if output.exists() or output.is_symlink():
        raise ValueError("Output already exists.")
    partial = store_root / f"{label}.sqlite3.partial"
    if partial.exists() or partial.is_symlink():
        raise ValueError("Unfinished import.")
    paths = [
        version_dir / FULLTEXT_DATABASE,
        store_root / f"{label}.sqlite3",
        store_root / SERVICE_CATALOG,
    ]
    before = _export_snapshot(paths)
    with (
        _export_database(paths[0]) as source,
        _export_database(paths[1]) as target,
        _export_database(paths[2]) as catalog,
    ):
        rows, source_version = _verified_export_rows(source, target, catalog, label)
    snapshots = {
        role: item["sha256"] for role, item in zip(("source", "target", "catalog"), before)
    }
    payload = {
        "format": "gradus-private-library-id-map",
        "version": 1,
        "library_label": label,
        "source_schema_version": source_version,
        "target_schema_version": source_version,
        "snapshots_sha256": snapshots,
        "verification_sha256": hashlib.sha256(
            json.dumps(snapshots, sort_keys=True).encode()
        ).hexdigest(),
        "full_migration_ready": False,
        "mappings": rows,
    }
    staged: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=parent, delete=False) as f:
            staged = Path(f.name)
            json.dump(payload, f, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        if _export_snapshot(paths) != before or partial.exists() or partial.is_symlink():
            raise ValueError("Export inputs changed.")
        # A hard link publishes a complete file atomically and refuses an existing name.
        os.link(staged, output)
        _fsync_directory(parent)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def main() -> int:
    """Run import, preview, or mutually exclusive private ID-map export."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version-dir", required=True, type=Path)
    parser.add_argument("--store-root", required=True, type=Path)
    parser.add_argument("--library-id", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--export-id-map", type=Path, metavar="PRIVATE_JSON")
    parser.add_argument(
        "--refresh-search-terms",
        action="store_true",
        help="also re-tokenize the full-text terms so BM25 counts repeated terms",
    )
    args = parser.parse_args()
    if args.export_id_map is not None:
        if args.refresh_search_terms:
            parser.error("Export cannot refresh search terms.")
        try:
            export_id_map(args.version_dir, args.store_root, args.library_id, args.export_id_map)
        except (OSError, ValueError, sqlite3.Error):
            print(
                "ID map export refused: inputs or publication could not be verified.",
                file=sys.stderr,
            )
            return 1
        print('{"exported": true, "full_migration_ready": false}')
        return 0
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
