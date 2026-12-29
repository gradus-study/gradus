"""Persistent per-library storage behind the service storage interface."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
from pathlib import Path
import re
import sqlite3
from typing import Iterable, Iterator
from uuid import UUID, uuid4, uuid5

from library_search_service.storage.tokenizer import tokenize

LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
FULLTEXT_DATABASE = "fulltext_index.sqlite3"
FULLTEXT_SCHEMA_VERSION = 9
STORAGE_TABLES = (
    "library_documents",
    "library_passages",
    "library_vectors",
    "library_vector_parameters",
    "library_identity",
)
MIGRATION_ID_MAP = "library_id_map"
MIGRATION_ID_NAMESPACE = UUID("a7d95ea5-8c12-5ae8-a4bc-8fe4b5b6a79c")


class OperationConflict(Exception):
    """The requested write cannot preserve the current stored vector representation."""


@dataclass(frozen=True)
class PendingPassage:
    """A vector-enabled passage waiting for a fingerprint-checked SQ8 code."""

    document_key: str
    chunk_id: str
    content: str
    content_fingerprint: str


def add_document(
    registry: LibraryRegistry,
    label: str,
    document_key: str,
    vector_enabled: bool,
    passages: list[dict[str, object]],
    figures: list[dict[str, object]],
) -> int:
    """Replace one document and all of its searchable source rows atomically."""
    store = registry.open(label)
    try:
        if len({str(row["chunk_id"]) for row in passages}) != len(passages):
            raise ValueError("Passage identifiers must be unique.")
        row_ids = registry.allocate_row_ids(len(passages))
        with store.transaction() as connection:
            internal_start = int(
                connection.execute("SELECT coalesce(max(id), 0) + 1 FROM chunks").fetchone()[0]
            )
            old_ids = [
                int(row[0])
                for row in connection.execute(
                    "SELECT internal_chunk_id FROM library_passages WHERE document_key=?",
                    (document_key,),
                )
            ]
            _delete_document_rows(connection, document_key, old_ids)
            connection.execute(
                "INSERT INTO library_documents(document_key, vector_enabled) VALUES (?, ?)",
                (document_key, int(vector_enabled)),
            )
            for offset, (passage, row_id) in enumerate(zip(passages, row_ids)):
                internal_id = internal_start + offset
                text = str(passage["text"])
                search_view = str(passage["search_view"])
                connection.execute(
                    """INSERT INTO chunks(
                        id, document_key, source_digest, file_name, page_index, page,
                        page_label, section, locator_kind, content, search_view, block_ids,
                        page_source, alignment_score, alignment_method, reference_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        internal_id,
                        document_key,
                        passage["source_digest"],
                        passage["file_name"],
                        passage["page_index"],
                        passage["page"],
                        passage["page_label"],
                        passage["section"],
                        passage["locator_kind"],
                        text,
                        search_view,
                        _json(passage["block_ids"]),
                        passage["page_source"],
                        passage["alignment_score"],
                        passage["alignment_method"],
                        passage["reference_text"],
                    ),
                )
                connection.execute(
                    "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
                    (internal_id, " ".join(tokenize(search_view)), document_key),
                )
                connection.execute(
                    """INSERT INTO library_passages(
                        chunk_id, internal_chunk_id, document_key, row_id,
                        content_fingerprint, vector_pending
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        passage["chunk_id"],
                        internal_id,
                        document_key,
                        row_id,
                        content_fingerprint(text),
                        int(vector_enabled),
                    ),
                )
            _insert_figures(connection, document_key, figures)
        return len(passages)
    except sqlite3.IntegrityError as exc:
        raise OperationConflict("The write conflicts with stored data.") from exc
    finally:
        store.close()


def remove_documents(
    registry: LibraryRegistry, label: str, document_key: str | None
) -> tuple[bool, int]:
    """Delete one document or every document in a label in one transaction."""
    store = registry.open(label, create=False)
    try:
        with store.transaction() as connection:
            if document_key is None:
                documents = [
                    str(row[0])
                    for row in connection.execute("SELECT document_key FROM library_documents")
                ]
            else:
                documents = [
                    str(row[0])
                    for row in connection.execute(
                        "SELECT document_key FROM library_documents WHERE document_key=?",
                        (document_key,),
                    )
                ]
            internal_ids = (
                [
                    int(row[0])
                    for row in connection.execute(
                        "SELECT internal_chunk_id FROM library_passages WHERE document_key IN ({})".format(
                            ",".join("?" for _ in documents) or "NULL"
                        ),
                        documents,
                    )
                ]
                if documents
                else []
            )
            passage_count = len(internal_ids)
            for key in documents:
                _delete_document_rows(connection, key)
        return bool(documents and passage_count or documents), passage_count
    finally:
        store.close()


def _delete_document_rows(
    connection: sqlite3.Connection, document_key: str, known_internal_ids: list[int] | None = None
) -> None:
    rows = known_internal_ids
    if rows is None:
        rows = [
            int(row[0])
            for row in connection.execute(
                "SELECT internal_chunk_id FROM library_passages WHERE document_key=?",
                (document_key,),
            )
        ]
    legacy_document_keys = {
        str(row[0])
        for row in connection.execute(
            """SELECT DISTINCT c.document_key
               FROM library_passages AS p
               JOIN chunks AS c ON c.id=p.internal_chunk_id
               WHERE p.document_key=?""",
            (document_key,),
        )
    }
    legacy_document_keys.add(document_key)
    for table in ("visual_labels", "visual_extras", "visual_blocks"):
        for legacy_key in sorted(legacy_document_keys):
            connection.execute(f"DELETE FROM {table} WHERE document_key=?", (legacy_key,))
    connection.execute(
        "DELETE FROM library_vectors WHERE chunk_id IN "
        "(SELECT chunk_id FROM library_passages WHERE document_key=?)",
        (document_key,),
    )
    connection.execute("DELETE FROM library_passages WHERE document_key=?", (document_key,))
    for internal_id in rows:
        connection.execute("DELETE FROM chunks_fts WHERE rowid=?", (internal_id,))
        connection.execute("DELETE FROM chunks WHERE id=?", (internal_id,))
    connection.execute("DELETE FROM library_documents WHERE document_key=?", (document_key,))


def _insert_figures(
    connection: sqlite3.Connection, document_key: str, figures: list[dict[str, object]]
) -> None:
    import json

    for figure in figures:
        visual = figure
        connection.execute(
            """INSERT INTO visual_blocks(
                asset_id, document_key, source_digest, parser_signature, file_name, block_id,
                block_order, kind, page_index, page, caption, page_context, bbox_json,
                figure_label_display, image_sha256, mime_type, size
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                visual["asset_id"],
                document_key,
                visual["source_digest"],
                visual["parser_signature"],
                visual["file_name"],
                visual["block_id"],
                visual["block_order"],
                visual["kind"],
                visual["page_index"],
                visual["page"],
                visual["caption"],
                visual["page_context"],
                json.dumps(visual["bbox"]) if visual["bbox"] is not None else None,
                visual["figure_label_display"],
                visual["image_sha256"],
                visual["mime_type"],
                visual["size"],
            ),
        )
        extras = visual["extras"]
        connection.execute(
            """INSERT INTO visual_extras(
                asset_id, document_key, bound_caption, caption_source, bind_side, bind_gap,
                bind_panel, bind_caption_block_id, front_matter, weak_candidate
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                visual["asset_id"],
                document_key,
                extras["bound_caption"],
                extras["caption_source"],
                extras["bind_side"],
                extras["bind_gap"],
                int(extras["bind_panel"]),
                extras["bind_caption_block_id"],
                int(extras["front_matter"]),
                int(extras["weak_candidate"]),
            ),
        )
        for label in visual["labels"]:
            connection.execute(
                """INSERT INTO visual_labels(
                    document_key, source_digest, asset_id, block_id, kind, label_key,
                    label_display, occurrence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    document_key,
                    visual["source_digest"],
                    visual["asset_id"],
                    visual["block_id"],
                    label["kind"],
                    label["label_key"],
                    label["label_display"],
                    label["occurrence"],
                ),
            )


def _json(value: object) -> str:
    import json

    return json.dumps(value, separators=(",", ":"))


def content_fingerprint(content: str) -> str:
    """Return a stable digest of the exact current passage text."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def legacy_chunk_id(
    document_key: str,
    locator_kind: str,
    page_index: int | None,
    section: str | None,
    content: str,
) -> str:
    """Return the stable passage identifier already exposed by the backend."""
    identity_page = None if locator_kind == "section" else page_index
    return hashlib.sha256(
        f"{document_key}|{locator_kind}|{identity_page}|{section}|{content}".encode(
            "utf-8", "replace"
        )
    ).hexdigest()[:32]


@contextmanager
def _immediate_transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run one durable transaction and roll it back on every failure."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


@dataclass
class LibraryStore:
    """Own one opaque library label and its SQLite connection."""

    label: str
    root: Path
    path: Path
    connection: sqlite3.Connection

    @classmethod
    def open(
        cls, root: Path, label: str, *, create: bool = True, read_only: bool = False
    ) -> LibraryStore:
        """Open a label under a configured root, never accepting a caller path."""
        root = Path(root).resolve()
        return cls._open_path(
            root, label, root / f"{label}.sqlite3", create=create, read_only=read_only
        )

    @classmethod
    def _open_path(
        cls,
        root: Path,
        label: str,
        path: Path,
        *,
        create: bool = True,
        read_only: bool = False,
    ) -> LibraryStore:
        """Open a store location that was selected by the registry."""
        if not LABEL.fullmatch(label):
            raise ValueError("Invalid library label.")
        root = Path(root).resolve()
        path = Path(path).resolve()
        if not create and not path.is_file():
            raise FileNotFoundError("Library store does not exist.")
        if not read_only:
            root.mkdir(parents=True, exist_ok=True)
        database = f"{path.as_uri()}?mode=ro" if read_only else str(path)
        connection = sqlite3.connect(database, timeout=30, isolation_level=None, uri=read_only)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=30000")
            if not read_only:
                if not create:
                    _require_existing_schema(connection)
                mode = str(connection.execute("PRAGMA journal_mode=DELETE").fetchone()[0]).lower()
                if mode != "delete":
                    raise sqlite3.DatabaseError(  # pragma: no cover -- SQLite refused its requested journal mode.
                        "Rollback journal mode is required."
                    )
                connection.execute("PRAGMA synchronous=FULL")
                _ensure_schema(connection, root, require_existing=not create)
        except BaseException:
            connection.close()
            raise
        return cls(label, root, path, connection)

    def close(self) -> None:
        """Close the owned database connection."""
        self.connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Run one durable transaction and roll it back on every failure."""
        with _immediate_transaction(self.connection) as connection:
            yield connection

    def register_document(self, document_key: str, vector_enabled: bool) -> None:
        """Record the global document identity and its label-local vector policy."""
        with self.transaction() as connection:
            connection.execute(
                """INSERT INTO library_documents(document_key, vector_enabled)
                   VALUES (?, ?)
                   ON CONFLICT(document_key) DO UPDATE SET
                   vector_enabled=excluded.vector_enabled""",
                (document_key, int(vector_enabled)),
            )

    def instance_id(self) -> str:
        """Return the persistent identity of this physical library database."""
        if (
            self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_identity'"
            ).fetchone()
            is None
        ):
            return ""
        row = self.connection.execute(
            "SELECT instance_id FROM library_identity WHERE singleton=1"
        ).fetchone()
        return "" if row is None else str(row[0])

    def list_pending_passages(self) -> list[PendingPassage]:
        """Return enabled passages queued for vector calculation in source order."""
        if (
            self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_passages'"
            ).fetchone()
            is None
        ):
            return []
        rows = self.connection.execute(
            """SELECT p.document_key, p.chunk_id, c.content, p.content_fingerprint
               FROM library_passages AS p
               JOIN chunks AS c ON c.id=p.internal_chunk_id
               JOIN library_documents AS d ON d.document_key=p.document_key
               WHERE p.vector_pending=1 AND d.vector_enabled=1
               ORDER BY p.internal_chunk_id"""
        )
        return [
            PendingPassage(str(document), str(chunk), str(content), str(fingerprint))
            for document, chunk, content, fingerprint in rows
        ]

    def list_vector_enabled_passages(self) -> list[PendingPassage]:
        """Return all passages belonging to vector-enabled documents ordered by row_id."""
        if (
            self.connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_passages'"
            ).fetchone()
            is None
        ):
            return []
        rows = self.connection.execute(
            """SELECT p.document_key, p.chunk_id, c.content, p.content_fingerprint
               FROM library_passages AS p
               JOIN chunks AS c ON c.id=p.internal_chunk_id
               JOIN library_documents AS d ON d.document_key=p.document_key
               WHERE d.vector_enabled=1
               ORDER BY p.row_id"""
        )
        return [
            PendingPassage(str(document), str(chunk), str(content), str(fingerprint))
            for document, chunk, content, fingerprint in rows
        ]

    def write_passage_code(self, chunk_id: str, expected_fingerprint: str, code: bytes) -> None:
        """Persist one raw SQ8 code only while its source passage still matches."""
        with self.transaction() as connection:
            row = connection.execute(
                """SELECT p.row_id, p.document_key, p.content_fingerprint, p.vector_pending,
                          c.content, d.vector_enabled, q.dimensions
                   FROM library_passages AS p
                   JOIN chunks AS c ON c.id=p.internal_chunk_id
                   JOIN library_documents AS d ON d.document_key=p.document_key
                   LEFT JOIN library_vector_parameters AS q ON q.singleton=1
                   WHERE p.chunk_id=?""",
                (chunk_id,),
            ).fetchone()
            if row is None:
                raise OperationConflict("The passage is no longer present for vector backfill.")
            row_id, _document_key, stored_fingerprint, pending, content, enabled, dimensions = row
            current_fingerprint = content_fingerprint(str(content))
            if (
                current_fingerprint != expected_fingerprint
                or str(stored_fingerprint) != expected_fingerprint
            ):
                raise OperationConflict("The passage changed during vector backfill.")
            if not int(enabled) or not int(pending):
                raise OperationConflict("The passage is not pending vector backfill.")
            if dimensions is None or len(code) != int(dimensions):
                raise ValueError("SQ8 code does not match the stored vector dimensions.")
            connection.execute(
                """INSERT INTO library_vectors(row_id, chunk_id, content_fingerprint, code)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(row_id) DO UPDATE SET chunk_id=excluded.chunk_id,
                       content_fingerprint=excluded.content_fingerprint, code=excluded.code""",
                (row_id, chunk_id, expected_fingerprint, sqlite3.Binary(code)),
            )

    def clear_passage_pending(self, chunk_id: str, expected_fingerprint: str) -> None:
        """Mark a passage complete only after its stored code still matches its text."""
        with self.transaction() as connection:
            row = connection.execute(
                """SELECT p.row_id, p.content_fingerprint, c.content, v.content_fingerprint
                   FROM library_passages AS p
                   JOIN chunks AS c ON c.id=p.internal_chunk_id
                   LEFT JOIN library_vectors AS v
                     ON v.row_id=p.row_id AND v.chunk_id=p.chunk_id
                   WHERE p.chunk_id=?""",
                (chunk_id,),
            ).fetchone()
            if row is None:
                raise OperationConflict("The passage is no longer present for vector backfill.")
            row_id, stored_fingerprint, content, vector_fingerprint = row
            current_fingerprint = content_fingerprint(str(content))
            if (
                current_fingerprint != expected_fingerprint
                or str(stored_fingerprint) != expected_fingerprint
                or vector_fingerprint != expected_fingerprint
            ):
                raise OperationConflict("The passage changed during vector backfill.")
            connection.execute(
                "UPDATE library_passages SET vector_pending=0 WHERE row_id=?",
                (row_id,),
            )

    def commit_passage_code(
        self,
        connection: sqlite3.Connection,
        chunk_id: str,
        expected_fingerprint: str,
        code: bytes,
        *,
        require_pending: bool = True,
    ) -> None:
        """Write one SQ8 code and clear vector_pending inside an active transaction."""
        row = connection.execute(
            """SELECT p.row_id, p.content_fingerprint, p.vector_pending,
                      c.content, d.vector_enabled, q.dimensions
               FROM library_passages AS p
               JOIN chunks AS c ON c.id=p.internal_chunk_id
               JOIN library_documents AS d ON d.document_key=p.document_key
               LEFT JOIN library_vector_parameters AS q ON q.singleton=1
               WHERE p.chunk_id=?""",
            (chunk_id,),
        ).fetchone()
        if row is None:
            raise OperationConflict("The passage is no longer present for vector backfill.")
        row_id, stored_fingerprint, pending, content, enabled, dimensions = row
        current_fingerprint = content_fingerprint(str(content))
        if (
            current_fingerprint != expected_fingerprint
            or str(stored_fingerprint) != expected_fingerprint
        ):
            raise OperationConflict("The passage changed during vector backfill.")
        if not int(enabled) or (require_pending and not int(pending)):
            raise OperationConflict("The passage is not pending vector backfill.")
        if dimensions is None or len(code) != int(dimensions):
            raise ValueError("SQ8 code does not match the stored vector dimensions.")
        connection.execute(
            """INSERT INTO library_vectors(row_id, chunk_id, content_fingerprint, code)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(row_id) DO UPDATE SET chunk_id=excluded.chunk_id,
                   content_fingerprint=excluded.content_fingerprint, code=excluded.code""",
            (row_id, chunk_id, expected_fingerprint, sqlite3.Binary(code)),
        )
        connection.execute(
            "UPDATE library_passages SET vector_pending=0 WHERE row_id=?",
            (row_id,),
        )


_STORAGE_DDL = (
    """
    CREATE TABLE IF NOT EXISTS library_documents (
        document_key TEXT PRIMARY KEY,
        vector_enabled INTEGER NOT NULL CHECK(vector_enabled IN (0, 1))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS library_passages (
        chunk_id TEXT PRIMARY KEY,
        internal_chunk_id INTEGER NOT NULL UNIQUE,
        document_key TEXT NOT NULL,
        row_id INTEGER NOT NULL UNIQUE,
        content_fingerprint TEXT NOT NULL,
        vector_pending INTEGER NOT NULL DEFAULT 0 CHECK(vector_pending IN (0, 1)),
        FOREIGN KEY(document_key) REFERENCES library_documents(document_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS library_passages_document
        ON library_passages(document_key)
    """,
    """
    CREATE TABLE IF NOT EXISTS library_vectors (
        row_id INTEGER PRIMARY KEY,
        chunk_id TEXT NOT NULL UNIQUE,
        content_fingerprint TEXT NOT NULL,
        code BLOB NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS library_vector_parameters (
        singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
        dimensions INTEGER NOT NULL,
        model_id TEXT NOT NULL,
        centroid BLOB NOT NULL,
        minima BLOB NOT NULL,
        ranges BLOB NOT NULL,
        clipped_ratio REAL,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS library_identity (
        singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
        instance_id TEXT NOT NULL
    )
    """,
)


def _require_existing_schema(connection: sqlite3.Connection) -> None:
    if (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'"
        ).fetchone()
        is None
    ):
        raise sqlite3.DatabaseError("Library store is empty.")


def _ensure_storage_tables(connection: sqlite3.Connection, *, require_existing: bool) -> None:
    with _immediate_transaction(connection):
        if require_existing:
            _require_existing_schema(connection)
        existing_tables = {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not set(STORAGE_TABLES).issubset(existing_tables):
            for statement in _STORAGE_DDL:
                connection.execute(statement)
        if (
            connection.execute("SELECT 1 FROM library_identity WHERE singleton=1").fetchone()
            is None
        ):
            connection.execute(
                "INSERT OR IGNORE INTO library_identity(singleton, instance_id) VALUES (1, ?)",
                (uuid4().hex,),
            )
        parameter_columns = {
            str(row[1])
            for row in connection.execute("PRAGMA table_info(library_vector_parameters)")
        }
        if "clipped_ratio" not in parameter_columns:
            connection.execute(
                "ALTER TABLE library_vector_parameters ADD COLUMN clipped_ratio REAL"
            )


def _ensure_schema(
    connection: sqlite3.Connection, root: Path, *, require_existing: bool = False
) -> None:
    new_fulltext = (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunks'"
        ).fetchone()
        is None
    )
    if require_existing:
        if new_fulltext:
            raise sqlite3.DatabaseError("Library store is empty.")
    else:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS chunks (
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
            CREATE INDEX IF NOT EXISTS chunks_document_key
                ON chunks(document_key);
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                search_text, document_key UNINDEXED, tokenize='unicode61'
            );
            CREATE TABLE IF NOT EXISTS visual_blocks (
                asset_id TEXT PRIMARY KEY, document_key TEXT NOT NULL, source_digest TEXT NOT NULL,
                parser_signature TEXT NOT NULL, file_name TEXT NOT NULL, block_id TEXT NOT NULL,
                block_order INTEGER NOT NULL, kind TEXT NOT NULL, page_index INTEGER, page INTEGER,
                caption TEXT NOT NULL DEFAULT '', page_context TEXT NOT NULL DEFAULT '', bbox_json TEXT,
                figure_label_display TEXT, image_sha256 TEXT NOT NULL, mime_type TEXT NOT NULL,
                size INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS visual_blocks_page
                ON visual_blocks(document_key, source_digest, page_index, block_order);
            CREATE INDEX IF NOT EXISTS visual_blocks_block
                ON visual_blocks(document_key, source_digest, block_id);
            CREATE TABLE IF NOT EXISTS visual_extras (
                asset_id TEXT PRIMARY KEY, document_key TEXT NOT NULL, bound_caption TEXT NOT NULL DEFAULT '',
                caption_source TEXT NOT NULL DEFAULT '', bind_side TEXT NOT NULL DEFAULT '', bind_gap REAL,
                bind_panel INTEGER NOT NULL DEFAULT 0, bind_caption_block_id TEXT NOT NULL DEFAULT '',
                front_matter INTEGER NOT NULL DEFAULT 0, weak_candidate INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS visual_extras_document
                ON visual_extras(document_key);
            CREATE TABLE IF NOT EXISTS visual_labels (
                document_key TEXT NOT NULL, source_digest TEXT NOT NULL, asset_id TEXT NOT NULL,
                block_id TEXT NOT NULL, kind TEXT NOT NULL, label_key TEXT NOT NULL,
                label_display TEXT NOT NULL, occurrence INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS visual_labels_lookup
                ON visual_labels(document_key, source_digest, kind, label_key);
            """
        )
        if new_fulltext:
            connection.execute(f"PRAGMA user_version={FULLTEXT_SCHEMA_VERSION}")
    _ensure_storage_tables(connection, require_existing=require_existing)
    rows = connection.execute(
        """SELECT id, document_key, locator_kind, page_index, section, content
           FROM chunks WHERE id NOT IN
           (SELECT internal_chunk_id FROM library_passages) ORDER BY id"""
    ).fetchall()
    if rows:
        row_ids = allocate_row_ids(root, len(rows))
        with _immediate_transaction(connection):
            connection.execute(
                """INSERT OR IGNORE INTO library_documents(document_key, vector_enabled)
                   SELECT DISTINCT c.document_key, 1 FROM chunks AS c
                   WHERE NOT EXISTS (
                       SELECT 1 FROM library_passages AS p WHERE p.internal_chunk_id=c.id
                   )"""
            )
            connection.executemany(
                """INSERT OR IGNORE INTO library_passages(
                       chunk_id, internal_chunk_id, document_key, row_id, content_fingerprint,
                       vector_pending
                   ) VALUES (?, ?, ?, ?, ?, 1)""",
                [
                    (
                        legacy_chunk_id(
                            str(document_key),
                            str(locator),
                            page_index,
                            None if section is None else str(section),
                            str(content),
                        ),
                        internal_id,
                        document_key,
                        row_id,
                        content_fingerprint(str(content)),
                    )
                    for (
                        internal_id,
                        document_key,
                        locator,
                        page_index,
                        section,
                        content,
                    ), row_id in zip(rows, row_ids, strict=True)
                ],
            )


class LibraryRegistry:
    """Map opaque labels to the configured data directory."""

    def __init__(self, root: Path, locations: dict[str, Path] | None = None) -> None:
        self.root = Path(root).resolve()
        self._locations = {label: Path(path).resolve() for label, path in (locations or {}).items()}
        self._locations_loaded = False

    def _load_locations(self, *, recover: bool = True) -> None:
        if self._locations_loaded:
            return
        catalog = self.root / "service-row-ids.sqlite3"
        if catalog.is_file():
            connection = sqlite3.connect(f"{catalog.as_uri()}?mode=ro", uri=True)
            try:
                pending_moves = bool(
                    connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='move_targets'"
                    ).fetchone()
                    and connection.execute("SELECT 1 FROM move_targets LIMIT 1").fetchone()
                )
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='library_locations'"
                ).fetchone():
                    for label, path in connection.execute(
                        "SELECT label, path FROM library_locations"
                    ):
                        self._locations.setdefault(label, Path(path))
            finally:
                connection.close()
            if pending_moves and recover:
                with _move_lock(self.root):
                    _recover_move_targets(self.root)
        self._locations_loaded = recover

    def open(self, label: str, *, create: bool = True, read_only: bool = False) -> LibraryStore:
        """Open one store without exposing filesystem paths to service callers."""
        self._load_locations(recover=not read_only)
        path = self._locations.get(label, self.root / f"{label}.sqlite3")
        store = LibraryStore._open_path(self.root, label, path, create=create, read_only=read_only)
        if label in self._locations and not read_only:
            connection = sqlite3.connect(self.root / "service-row-ids.sqlite3")
            try:
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS library_locations "
                    "(label TEXT PRIMARY KEY, path TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT INTO library_locations VALUES (?, ?) "
                    "ON CONFLICT(label) DO UPDATE SET path=excluded.path",
                    (label, str(path)),
                )
                connection.commit()
            finally:
                connection.close()
        return store

    def labels(self) -> list[str]:
        """Return labels backed by database files in the configured service directory."""
        self._load_locations()
        if not self.root.is_dir():
            return []
        return sorted(
            {
                path.stem
                for path in self.root.glob("*.sqlite3")
                if path.name != "service-row-ids.sqlite3" and LABEL.fullmatch(path.stem)
            }
            | set(self._locations)
        )

    def delete(self, label: str) -> tuple[bool, int]:
        """Remove the physical store and its service-directory registration."""
        if not LABEL.fullmatch(label):
            raise ValueError("Invalid library label.")
        self._load_locations()
        with _move_lock(self.root):
            _recover_move_targets(self.root)
            path = self._locations.get(label, self.root / f"{label}.sqlite3")
            existed = path.is_file()
            count = 0
            if existed:
                store = self.open(label, create=False)
                try:
                    count = int(
                        store.connection.execute(
                            "SELECT count(*) FROM library_passages"
                        ).fetchone()[0]
                    )
                finally:
                    store.close()
                for suffix in ("", "-journal", "-wal", "-shm"):
                    Path(f"{path}{suffix}").unlink(missing_ok=True)
            catalog = self.root / "service-row-ids.sqlite3"
            if catalog.is_file():
                connection = sqlite3.connect(catalog)
                try:
                    if connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_locations'"
                    ).fetchone():
                        connection.execute("DELETE FROM library_locations WHERE label=?", (label,))
                    if connection.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='move_targets'"
                    ).fetchone():
                        connection.execute(
                            "DELETE FROM move_targets WHERE source_path=? OR target_path=?",
                            (str(path), str(path)),
                        )
                    connection.commit()
                finally:
                    connection.close()
            self._locations.pop(label, None)
            return existed, count

    def allocate_row_ids(self, count: int) -> list[int]:
        """Allocate contiguous durable ids unique across all stores in this service."""
        return allocate_row_ids(self.root, count)

    def allocate_row_id(self) -> int:
        """Allocate a durable id unique across all stores in this service."""
        return self.allocate_row_ids(1)[0]


def allocate_row_ids(root: Path, count: int) -> list[int]:
    """Allocate contiguous positive FAISS ids in one durable transaction."""
    if count < 0:
        raise ValueError("Row id count must be non-negative.")
    if count == 0:
        return []
    path = Path(root).resolve() / "service-row-ids.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS row_ids (row_id INTEGER PRIMARY KEY AUTOINCREMENT)"
        )
        with _immediate_transaction(connection):
            current = int(
                connection.execute(
                    "SELECT max("
                    "coalesce((SELECT max(row_id) FROM row_ids), 0), "
                    "coalesce((SELECT seq FROM sqlite_sequence WHERE name='row_ids'), 0)"
                    ")"
                ).fetchone()[0]
            )
            end = current + count
            connection.execute("INSERT INTO row_ids(row_id) VALUES (?)", (end,))
        return list(range(current + 1, end + 1))
    finally:
        connection.close()


def allocate_row_id(root: Path) -> int:
    """Return a durable positive FAISS id from the service-wide sequence."""
    return allocate_row_ids(root, 1)[0]


def deterministic_import_id(label: str, entity_kind: str, old_id: str) -> str:
    """Derive a stable service identifier from one label-scoped legacy identifier."""
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid library label.")
    if entity_kind not in {"document", "passage"} or not old_id:
        raise ValueError("Invalid migration identifier.")
    identity = f"gradus-library-import-v1\0{label}\0{entity_kind}\0{old_id}"
    return str(uuid5(MIGRATION_ID_NAMESPACE, identity))


def read_migration_id_map(root: Path, label: str) -> dict[str, dict[str, str]]:
    """Read migration-only legacy mappings without creating service metadata."""
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid library label.")
    path = Path(root).resolve() / "service-row-ids.sqlite3"
    if not path.is_file():
        return {"document": {}, "passage": {}}
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    try:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (MIGRATION_ID_MAP,)
        ).fetchone():
            return {"document": {}, "passage": {}}
        return {
            kind: {
                str(old_id): str(new_id)
                for old_id, new_id in connection.execute(
                    f"SELECT old_id, new_id FROM {MIGRATION_ID_MAP} "
                    "WHERE library_label=? AND entity_kind=?",
                    (label, kind),
                )
            }
            for kind in ("document", "passage")
        }
    finally:
        connection.close()


def record_migration_id_map(
    root: Path, label: str, mappings: Iterable[tuple[str, str, str]]
) -> None:
    """Persist deterministic legacy-to-service ids for migration tooling only."""
    if not LABEL.fullmatch(label):
        raise ValueError("Invalid library label.")
    path = Path(root).resolve() / "service-row-ids.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute(
            f"""CREATE TABLE IF NOT EXISTS {MIGRATION_ID_MAP} (
                    library_label TEXT NOT NULL,
                    entity_kind TEXT NOT NULL CHECK(entity_kind IN ('document', 'passage')),
                    old_id TEXT NOT NULL,
                    new_id TEXT NOT NULL,
                    PRIMARY KEY(library_label, entity_kind, old_id),
                    UNIQUE(entity_kind, new_id)
                )"""
        )
        connection.execute("BEGIN IMMEDIATE")
        try:
            for entity_kind, old_id, new_id in mappings:
                expected = deterministic_import_id(label, entity_kind, old_id)
                if expected != new_id:
                    raise ValueError("Migration id does not match its deterministic mapping.")
                connection.execute(
                    f"""INSERT INTO {MIGRATION_ID_MAP}
                        (library_label, entity_kind, old_id, new_id) VALUES (?, ?, ?, ?)
                        ON CONFLICT(library_label, entity_kind, old_id) DO NOTHING""",
                    (label, entity_kind, old_id, new_id),
                )
                existing = connection.execute(
                    f"""SELECT new_id FROM {MIGRATION_ID_MAP}
                        WHERE library_label=? AND entity_kind=? AND old_id=?""",
                    (label, entity_kind, old_id),
                ).fetchone()
                if existing is None or str(existing[0]) != new_id:
                    raise ValueError("A legacy id already maps to a different service id.")
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
    finally:
        connection.close()


@contextmanager
def _move_lock(root: Path) -> Iterator[None]:
    # Recovery must never mistake a live move's empty destination for an orphan.
    root.mkdir(parents=True, exist_ok=True)
    with (root / "store-operations.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _recover_move_targets(root: Path) -> None:
    catalog = root / "service-row-ids.sqlite3"
    if not catalog.is_file():
        # A fresh service directory has no interrupted move to recover.
        return
    connection = sqlite3.connect(catalog, isolation_level=None)
    try:
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='move_targets'"
        ).fetchone():
            return
        for source_path, target_path in connection.execute(
            "SELECT source_path, target_path FROM move_targets"
        ).fetchall():
            # Opening the source first lets SQLite recover its multi-file journal.
            source = sqlite3.connect(source_path)
            try:
                source.execute("SELECT count(*) FROM sqlite_master").fetchone()
            finally:
                source.close()
            target = Path(target_path)
            if target.exists():
                destination = sqlite3.connect(target)
                try:
                    tables = [
                        name
                        for _, name, kind, *_ in destination.execute("PRAGMA table_list")
                        if kind in {"table", "virtual"}
                        and not name.startswith("sqlite_")
                        and name != "library_identity"
                    ]
                    empty = all(
                        destination.execute(
                            'SELECT 1 FROM "' + name.replace('"', '""') + '" LIMIT 1'
                        ).fetchone()
                        is None
                        for name in tables
                    )
                finally:
                    destination.close()
                if empty:
                    target.unlink()
            connection.execute("DELETE FROM move_targets WHERE target_path=?", (target_path,))
    finally:
        connection.close()


def move_document(
    registry: LibraryRegistry,
    source_label: str,
    target_label: str,
    document_key: str,
    *,
    stage_hook: object = None,
) -> int:
    """Move atomically, removing only an empty destination created by this move."""
    registry._load_locations()
    with _move_lock(registry.root):
        _recover_move_targets(registry.root)
        source = registry.open(source_label, create=False)
        source_path = source.path
        source.close()
        if not LABEL.fullmatch(target_label):
            raise ValueError("Invalid library label.")
        target_path = registry._locations.get(
            target_label, registry.root / f"{target_label}.sqlite3"
        )
        if not target_path.exists():
            catalog = sqlite3.connect(
                registry.root / "service-row-ids.sqlite3", isolation_level=None
            )
            try:
                catalog.execute("PRAGMA journal_mode=DELETE")
                catalog.execute("PRAGMA synchronous=FULL")
                catalog.execute(
                    "CREATE TABLE IF NOT EXISTS move_targets "
                    "(source_path TEXT NOT NULL, target_path TEXT PRIMARY KEY)"
                )
                # Persist intent before creating the file, including schema initialization.
                catalog.execute(
                    "INSERT INTO move_targets VALUES (?, ?)", (str(source_path), str(target_path))
                )
            finally:
                catalog.close()
        try:
            if callable(stage_hook):
                stage_hook("before_target_create")
            return _move_document(
                registry, source_label, target_label, document_key, stage_hook=stage_hook
            )
        finally:
            _recover_move_targets(registry.root)


def _move_document(
    registry: LibraryRegistry,
    source_label: str,
    target_label: str,
    document_key: str,
    *,
    stage_hook: object = None,
) -> int:
    """Move one document and all indexed rows in one attached rollback-journal transaction."""
    if source_label == target_label:
        raise ValueError("Source and target labels must differ.")
    source = registry.open(source_label, create=False)
    try:
        target = registry.open(target_label)
    except BaseException:
        source.close()
        raise
    alias = "destination_store"
    if source.path == target.path:
        source.close()
        target.close()
        raise ValueError("Different library labels must map to different stores.")

    def stage(name: str) -> None:
        if callable(stage_hook):
            stage_hook(name)

    try:
        stage("target_created")
        source.connection.execute(f"ATTACH DATABASE ? AS {alias}", (str(target.path),))
        mode = str(source.connection.execute(f"PRAGMA {alias}.journal_mode").fetchone()[0]).lower()
        if mode == "wal":
            # SQLite cannot atomically commit attached files while either uses WAL.
            raise sqlite3.DatabaseError(  # pragma: no cover -- the registry forces DELETE before ATTACH.
                "Attached destination must use rollback journal mode."
            )
        source.connection.execute(f"PRAGMA {alias}.synchronous=FULL")
        with source.transaction() as connection:
            doc = connection.execute(
                "SELECT vector_enabled FROM library_documents WHERE document_key=?",
                (document_key,),
            ).fetchone()
            if doc is None:
                return 0
            passage_rows = connection.execute(
                """SELECT m.chunk_id, m.internal_chunk_id, m.row_id, m.content_fingerprint,
                          c.document_key, c.source_digest, c.file_name, c.page_index, c.page,
                          c.page_label, c.section, c.locator_kind, c.content, c.search_view,
                          c.block_ids, c.page_source, c.alignment_score, c.alignment_method,
                          c.reference_text, m.vector_pending
                   FROM library_passages AS m JOIN chunks AS c ON c.id=m.internal_chunk_id
                   WHERE m.document_key=? ORDER BY m.internal_chunk_id""",
                (document_key,),
            ).fetchall()
            legacy_document_keys = sorted({str(row[4]) for row in passage_rows})
            stage("read_source")
            connection.execute(
                f"INSERT INTO {alias}.library_documents SELECT document_key, vector_enabled "
                "FROM main.library_documents WHERE document_key=?",
                (document_key,),
            )
            stage("copy_document")
            target_max = int(
                connection.execute(f"SELECT coalesce(max(id), 0) FROM {alias}.chunks").fetchone()[0]
            )
            old_to_new: dict[int, int] = {}
            columns = (
                "document_key, source_digest, file_name, page_index, page, page_label, section, "
                "locator_kind, content, search_view, block_ids, page_source, alignment_score, "
                "alignment_method, reference_text"
            )
            for offset, row in enumerate(passage_rows, 1):
                old_to_new[int(row[1])] = target_max + offset
                connection.execute(
                    f"INSERT INTO {alias}.chunks(id, {columns}) VALUES (?, "
                    + ",".join("?" for _ in range(15))
                    + ")",
                    (target_max + offset, *row[4:19]),
                )
                connection.execute(
                    f"INSERT INTO {alias}.chunks_fts(rowid, search_text, document_key) "
                    "SELECT ?, search_text, document_key FROM main.chunks_fts WHERE rowid=?",
                    (target_max + offset, row[1]),
                )
            stage("copy_passages")
            for table in ("visual_blocks", "visual_extras", "visual_labels"):
                source_exists = connection.execute(
                    "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                target_exists = connection.execute(
                    f"SELECT 1 FROM {alias}.sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if source_exists and target_exists:
                    fields = [
                        str(column[1])
                        for column in connection.execute(f"PRAGMA main.table_info({table})")
                    ]
                    field_list = ", ".join(fields)
                    for legacy_key in legacy_document_keys:
                        connection.execute(
                            f"INSERT INTO {alias}.{table} ({field_list}) "
                            f"SELECT {field_list} FROM main.{table} WHERE document_key=?",
                            (legacy_key,),
                        )
            stage("copy_visuals")
            params = connection.execute(
                "SELECT dimensions, model_id, centroid, minima, ranges "
                "FROM main.library_vector_parameters WHERE singleton=1"
            ).fetchone()
            target_params = connection.execute(
                f"""SELECT dimensions, model_id, centroid, minima, ranges
                    FROM {alias}.library_vector_parameters WHERE singleton=1"""
            ).fetchone()
            target_had_vectors = bool(
                connection.execute(f"SELECT count(*) FROM {alias}.library_vectors").fetchone()[0]
            )
            incompatible_parameters = (
                params is not None and target_had_vectors and target_params != params
            )
            for row in passage_rows:
                old_id = int(row[1])
                new_id = old_to_new[old_id]
                connection.execute(
                    f"""INSERT INTO {alias}.library_passages
                        (chunk_id, internal_chunk_id, document_key, row_id, content_fingerprint,
                         vector_pending)
                        VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        row[0],
                        new_id,
                        document_key,
                        row[2],
                        row[3],
                        int(bool(doc[0]) and incompatible_parameters) or int(row[-1]),
                    ),
                )
                if incompatible_parameters:
                    continue
                vector = connection.execute(
                    "SELECT row_id, chunk_id, content_fingerprint, code "
                    "FROM main.library_vectors WHERE chunk_id=?",
                    (row[0],),
                ).fetchone()
                if vector is not None:
                    connection.execute(
                        f"""INSERT INTO {alias}.library_vectors
                            (row_id, chunk_id, content_fingerprint, code) VALUES (?, ?, ?, ?)""",
                        tuple(vector),
                    )
            if params is not None and not incompatible_parameters:
                if target_params is None or not target_had_vectors:
                    connection.execute(
                        f"DELETE FROM {alias}.library_vector_parameters WHERE singleton=1"
                    )
                    connection.execute(
                        f"""INSERT INTO {alias}.library_vector_parameters
                            (singleton, dimensions, model_id, centroid, minima, ranges)
                            VALUES (1, ?, ?, ?, ?, ?)""",
                        tuple(params),
                    )
            elif params is None and any(
                connection.execute(
                    "SELECT 1 FROM main.library_vectors WHERE chunk_id=?",
                    (row[0],),
                ).fetchone()
                is not None
                for row in passage_rows
            ):
                raise sqlite3.IntegrityError("Source vectors are missing quantizer parameters.")
            stage("copy_vectors_and_settings")
            for table in ("visual_labels", "visual_extras", "visual_blocks"):
                exists = connection.execute(
                    "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone()
                if exists:
                    for legacy_key in legacy_document_keys:
                        connection.execute(
                            f"DELETE FROM main.{table} WHERE document_key=?", (legacy_key,)
                        )
            connection.execute(
                """DELETE FROM main.library_vectors
                   WHERE chunk_id IN (SELECT chunk_id FROM main.library_passages WHERE document_key=?)""",
                (document_key,),
            )
            fts_ids = [int(row[1]) for row in passage_rows]
            for internal_id in fts_ids:
                connection.execute("DELETE FROM main.chunks_fts WHERE rowid=?", (internal_id,))
                connection.execute("DELETE FROM main.chunks WHERE id=?", (internal_id,))
            connection.execute(
                "DELETE FROM main.library_passages WHERE document_key=?", (document_key,)
            )
            connection.execute(
                "DELETE FROM main.library_documents WHERE document_key=?", (document_key,)
            )
            stage("delete_source")
            stage("before_commit")
        stage("after_commit")
        return len(passage_rows)
    finally:
        try:
            source.connection.execute(f"DETACH DATABASE {alias}")
        except sqlite3.Error:
            pass
        source.close()
        target.close()
