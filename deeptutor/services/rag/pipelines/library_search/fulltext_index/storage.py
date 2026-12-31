"""SQLite storage for page-located parsed text and visual lookup tables."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterable

from deeptutor.services.file_io import atomic_write_json
from deeptutor.services.rag.factory import LIBRARY_SEARCH_PROVIDER as PROVIDER
from deeptutor.services.rag.tm_blocks.search_view import SearchViewBuilder

from .tokenizer import tokenize

DB_FILENAME = "fulltext_index.sqlite3"
# 8 -> 9 (catalog section titles in the search view).
SCHEMA_VERSION = 9
BUSY_TIMEOUT_MS = 5000
CHUNK_SIZE = 800
CHUNK_OVERLAP = 100


class FtsStorageError(RuntimeError):
    """A read or write failed; callers must not turn this into "no hits"."""


class FtsSchemaMismatch(FtsStorageError):
    """The persisted tokenizer/schema is not compatible with this release."""


class NeedsReindexError(RuntimeError):
    """A published index cannot be written until the KB is rebuilt."""

    error_type = "fts_schema_mismatch"
    needs_reindex = True

    def __init__(self, message: str) -> None:
        self.message = str(message)
        super().__init__(self.message)

    def to_detail(self) -> dict[str, Any]:
        return {
            "error_type": self.error_type,
            "needs_reindex": self.needs_reindex,
            "message": self.message,
        }


class VisualIndexSchema:
    """Create and validate the page/label lookup tables for tm_blocks visuals."""

    TABLES = frozenset({"visual_blocks", "visual_labels"})

    @classmethod
    def create(cls, connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE visual_blocks (
                asset_id TEXT PRIMARY KEY,
                document_key TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                parser_signature TEXT NOT NULL,
                file_name TEXT NOT NULL,
                block_id TEXT NOT NULL,
                block_order INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('image', 'chart', 'table')),
                page_index INTEGER,
                page INTEGER,
                caption TEXT NOT NULL DEFAULT '',
                page_context TEXT NOT NULL DEFAULT '',
                bbox_json TEXT,
                figure_label_display TEXT,
                image_sha256 TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size INTEGER NOT NULL,
                UNIQUE(document_key, source_digest, block_id)
            );
            CREATE INDEX visual_blocks_page
                ON visual_blocks(document_key, source_digest, page_index, block_order);
            CREATE INDEX visual_blocks_block
                ON visual_blocks(document_key, source_digest, block_id);
            CREATE TABLE visual_labels (
                document_key TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                asset_id TEXT NOT NULL,
                block_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('figure', 'table')),
                label_key TEXT NOT NULL,
                label_display TEXT NOT NULL,
                occurrence INTEGER NOT NULL,
                PRIMARY KEY(document_key, source_digest, asset_id, kind, label_key)
            );
            CREATE INDEX visual_labels_lookup
                ON visual_labels(document_key, source_digest, kind, label_key);
            """
        )
        VisualExtrasSchema.ensure(connection)

    @classmethod
    def is_available(cls, connection: sqlite3.Connection) -> bool:
        rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        return cls.TABLES.issubset({str(row[0]) for row in rows})


class VisualExtrasSchema:
    """Additive table: bound captions, front-matter and weak flags.

    Created with IF NOT EXISTS and deliberately outside ``VisualIndexSchema.TABLES``
    and ``SCHEMA_VERSION``: indexes built without it stay readable (no rows,
    so no bound caption, no exclusion, no weak flag).
    """

    TABLE = "visual_extras"

    @classmethod
    def ensure(cls, connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS visual_extras (
                asset_id TEXT PRIMARY KEY,
                document_key TEXT NOT NULL,
                bound_caption TEXT NOT NULL DEFAULT '',
                caption_source TEXT NOT NULL DEFAULT '',
                bind_side TEXT NOT NULL DEFAULT '',
                bind_gap REAL,
                bind_panel INTEGER NOT NULL DEFAULT 0,
                bind_caption_block_id TEXT NOT NULL DEFAULT '',
                front_matter INTEGER NOT NULL DEFAULT 0,
                weak_candidate INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS visual_extras_document ON visual_extras(document_key)"
        )

class LocatorSchema:
    """Validate locator and body-reference columns used by the current schema."""

    COLUMNS = frozenset(
        {
            "page_source",
            "alignment_score",
            "alignment_method",
            "reference_text",
        }
    )

    @classmethod
    def columns(cls, connection: sqlite3.Connection) -> set[str]:
        """Return current chunk column names."""
        return {str(row[1]) for row in connection.execute("PRAGMA table_info(chunks)").fetchall()}

    @classmethod
    def is_available(cls, connection: sqlite3.Connection) -> bool:
        """Return whether all locator columns exist."""
        return cls.COLUMNS.issubset(cls.columns(connection))

    @classmethod
    def assert_schema(
        cls,
        connection: sqlite3.Connection,
    ) -> None:
        """Reject old tokenizer or missing locator schemas."""
        try:
            found = int(connection.execute("PRAGMA user_version").fetchone()[0])
        except (sqlite3.Error, TypeError, ValueError) as exc:
            raise FtsStorageError(f"Could not read fulltext_index schema version: {exc}") from exc
        if found != SCHEMA_VERSION:
            raise FtsSchemaMismatch(
                f"full-text index schema {found} is outdated "
                f"(expected {SCHEMA_VERSION}); "
                "rebuild this knowledge base."
            )
        if not cls.is_available(connection):
            raise FtsSchemaMismatch(
                "full-text index is missing aligned page locator columns; rebuild this knowledge base."
            )
        if not VisualIndexSchema.is_available(connection):
            raise FtsSchemaMismatch(
                "full-text index is missing visual block lookup tables; rebuild this knowledge base."
            )

    @classmethod
    def define(cls, connection: sqlite3.Connection) -> sqlite3.Connection:
        """Create the current schema in an empty database."""
        connection.executescript(
            """
            CREATE TABLE chunks (
                id INTEGER PRIMARY KEY,
                document_key TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                file_name TEXT NOT NULL,
                page_index INTEGER,
                page INTEGER,
                page_label TEXT,
                section TEXT,
                locator_kind TEXT NOT NULL CHECK(locator_kind IN ('page', 'section')),
                content TEXT NOT NULL,
                search_view TEXT NOT NULL DEFAULT '',
                block_ids TEXT NOT NULL DEFAULT '[]',
                page_source TEXT,
                alignment_score REAL,
                alignment_method TEXT,
                reference_text TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX chunks_document_key ON chunks(document_key);
            CREATE INDEX chunks_file_name ON chunks(file_name);
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                search_text,
                document_key UNINDEXED,
                tokenize='unicode61'
            );
            """
        )
        VisualIndexSchema.create(connection)
        connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        connection.commit()
        return connection

    @classmethod
    def write_metadata(
        cls,
        storage_dir: Path,
        *,
        catalog_missing: Sequence[str] | None = None,
    ) -> None:
        """Write provider metadata with the selected schema version.

        ``catalog_missing`` lists the document keys whose catalog
        (parse cache headings) was not ready at index time, so their search
        views carry no section title until the next rebuild. It is written
        only when given.
        """
        target = Path(storage_dir)
        extra: dict[str, Any] = {}
        if catalog_missing is not None:
            extra["catalog_missing"] = sorted({str(key) for key in catalog_missing})
        atomic_write_json(
            target / "meta.json",
            {
                **extra,
                "version": target.name,
                "signature": PROVIDER,
                "provider": PROVIDER,
                "schema_version": SCHEMA_VERSION,
                "derivations": {
                    SearchViewBuilder.name: {
                        "name": SearchViewBuilder.name,
                        "version": SearchViewBuilder.version,
                    }
                },
                "layout": "flat",
                "state": "published",
                "readiness_verified": True,
                "created_at": (datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"),
            },
        )


def chunk_page(
    text: str,
    *,
    size: int = CHUNK_SIZE,
    overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    """Return bounded character chunks with deterministic adjacent overlap."""
    value = str(text or "")
    if not value.strip():
        return []
    if len(value) <= size:
        return [value]
    step = max(1, size - overlap)
    return [
        value[start : start + size]
        for start in range(0, len(value), step)
        if value[start : start + size].strip()
    ]


PARSE_SIGNATURES_FILENAME = "parse_signatures.json"


def read_parse_signatures(storage_dir: Path) -> dict[str, dict[str, str]]:
    """``document_key -> {source_digest, engine, parser_signature}`` of one index.

    Records which parse-cache signature each document was indexed from, so the
    tree catalog and section view read the tm_blocks file of that signature.
    Missing or unreadable file: empty mapping.
    """
    try:
        payload = json.loads(
            (Path(storage_dir) / PARSE_SIGNATURES_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    records = payload.get("documents") if isinstance(payload, dict) else None
    if not isinstance(records, dict):
        return {}
    return {
        str(key): {str(k): str(v) for k, v in value.items()}
        for key, value in records.items()
        if isinstance(value, dict)
    }


def write_parse_signatures(
    storage_dir: Path,
    records: Mapping[str, Mapping[str, str]],
    *,
    replaced: Iterable[str] = (),
    merge: bool = False,
) -> None:
    """Write the signature records; with ``merge`` keep other documents' entries."""
    merged: dict[str, Any] = {}
    if merge:
        gone = {str(key) for key in replaced}
        merged = {
            key: value
            for key, value in read_parse_signatures(storage_dir).items()
            if key not in gone
        }
    merged.update({str(key): dict(value) for key, value in records.items()})
    if not merged and not merge:
        return
    atomic_write_json(
        Path(storage_dir) / PARSE_SIGNATURES_FILENAME, {"version": 1, "documents": merged}
    )


def database_path(storage_dir: Path) -> Path:
    return Path(storage_dir) / DB_FILENAME


def connect_database(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    """Open a read-only FTS connection.

    ``immutable`` (read-only only) promises the database file will not change
    while the connection is open. SQLite then reads it without the journal
    sidecars a WAL database otherwise creates (``-wal``/``-shm``), so a
    diagnostic reader leaves the index directory exactly as it found it. It is
    off by default: live readers must still see a writer's WAL.
    """
    target = Path(path)
    connection: sqlite3.Connection | None = None
    try:
        query = "mode=ro&immutable=1" if immutable else "mode=ro"
        connection = sqlite3.connect(
            f"{target.resolve().as_uri()}?{query}",
            uri=True,
            timeout=5,
        )
        connection.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        # Force SQLite to open the file before returning the connection.
        connection.execute("PRAGMA data_version").fetchone()
        return connection
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()
        raise FtsStorageError(f"Could not open fulltext_index database {target}: {exc}") from exc
    except FtsStorageError:
        if connection is not None:
            connection.close()
        raise


def assert_current_schema(connection: sqlite3.Connection) -> None:
    """Reject indexes written by an older tokenizer/schema instead of mixing them."""
    LocatorSchema.assert_schema(connection)


def schema_is_current(path: Path) -> bool:
    """Return whether an existing database is safe for this release to use."""
    connection = connect_database(path)
    try:
        try:
            assert_current_schema(connection)
            return True
        except FtsSchemaMismatch:
            return False
    finally:
        connection.close()


def create_memory_database() -> sqlite3.Connection:
    """An empty index in memory, for a few passages searched once and then dropped."""
    return LocatorSchema.define(sqlite3.connect(":memory:"))


def replace_document(
    connection: sqlite3.Connection,
    *,
    document_key: str,
    chunks: Iterable[dict[str, Any]],
) -> int:
    """Replace all chunks for one source document.

    ``content`` remains the source view. FTS indexes ``search_view``; a missing
    or empty search view falls back to the original content.
    """
    old_ids = [
        int(row[0])
        for row in connection.execute(
            "SELECT id FROM chunks WHERE document_key = ?", (document_key,)
        )
    ]
    if old_ids:
        placeholders = ",".join("?" for _ in old_ids)
        connection.execute(f"DELETE FROM chunks WHERE id IN ({placeholders})", old_ids)
        connection.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})", old_ids)

    count = 0
    for chunk in chunks:
        content = str(chunk["content"])
        search_view = str(chunk.get("search_view") or "") or content
        tokenized = " ".join(tokenize(search_view))
        cursor = connection.execute(
            """
            INSERT INTO chunks(
                document_key, source_digest, file_name, page_index, page,
                page_label, section, locator_kind, content, search_view,
                block_ids, page_source, alignment_score, alignment_method
                , reference_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(chunk["document_key"]),
                str(chunk["source_digest"]),
                str(chunk["file_name"]),
                chunk.get("page_index"),
                chunk.get("page"),
                chunk.get("page_label"),
                chunk.get("section"),
                str(chunk["locator_kind"]),
                content,
                search_view,
                json.dumps(
                    [str(block_id) for block_id in chunk.get("block_ids", [])],
                    ensure_ascii=False,
                ),
                chunk.get("page_source"),
                chunk.get("alignment_score"),
                chunk.get("alignment_method"),
                str(chunk.get("reference_text") or ""),
            ),
        )
        connection.execute(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
            (cursor.lastrowid, tokenized, str(chunk["document_key"])),
        )
        count += 1
    return count


def optimize(connection: sqlite3.Connection) -> None:
    connection.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('optimize')")


def write_meta(storage_dir: Path) -> None:
    LocatorSchema.write_metadata(storage_dir)


__all__ = [
    "CHUNK_OVERLAP",
    "CHUNK_SIZE",
    "DB_FILENAME",
    "FtsSchemaMismatch",
    "FtsStorageError",
    "LocatorSchema",
    "VisualExtrasSchema",
    "PROVIDER",
    "SCHEMA_VERSION",
    "VisualIndexSchema",
    "assert_current_schema",
    "chunk_page",
    "connect_database",
    "database_path",
    "optimize",
    "schema_is_current",
    "write_meta",
]
