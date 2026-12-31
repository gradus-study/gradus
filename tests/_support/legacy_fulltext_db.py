"""Synthetic legacy full-text SQLite databases for migration and parser tests.

The backend no longer contains the legacy reader/writer, so tests that exercise a
one-time migration or a legacy-shaped chunk scanner build the old schema locally.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
import json
from pathlib import Path
import sqlite3
from typing import Any

from deeptutor.services.rag.pipelines.library_search.tokenizer import tokenize

LEGACY_DB_FILENAME = "fulltext_index.sqlite3"
LEGACY_SCHEMA_VERSION = 9

_CHUNKS_SCHEMA = """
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

_VISUAL_SCHEMA = """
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
CREATE TABLE visual_extras (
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
);
CREATE INDEX visual_extras_document ON visual_extras(document_key);
"""


def create_legacy_database(
    path: Path,
    *,
    schema_version: int = LEGACY_SCHEMA_VERSION,
    with_visuals: bool = True,
) -> sqlite3.Connection:
    """Create the legacy full-text schema in ``path`` and return an open connection."""
    connection = sqlite3.connect(path)
    connection.executescript(_CHUNKS_SCHEMA)
    if with_visuals:
        connection.executescript(_VISUAL_SCHEMA)
    connection.execute(f"PRAGMA user_version={schema_version}")
    connection.commit()
    return connection


def insert_legacy_chunks(
    connection: sqlite3.Connection,
    chunks: Iterable[Mapping[str, Any]],
) -> int:
    """Insert chunks and matching FTS rows, as the legacy writer did."""
    count = 0
    for chunk in chunks:
        content = str(chunk["content"])
        search_view = str(chunk.get("search_view") or "") or content
        cursor = connection.execute(
            """
            INSERT INTO chunks(
                document_key, source_digest, file_name, page_index, page, page_label,
                section, locator_kind, content, search_view, block_ids, page_source,
                alignment_score, alignment_method, reference_text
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
                json.dumps([str(value) for value in chunk.get("block_ids", [])]),
                chunk.get("page_source"),
                chunk.get("alignment_score"),
                chunk.get("alignment_method"),
                str(chunk.get("reference_text") or ""),
            ),
        )
        connection.execute(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
            (cursor.lastrowid, " ".join(tokenize(search_view)), str(chunk["document_key"])),
        )
        count += 1
    return count


def write_legacy_published_metadata(
    storage_dir: Path,
    *,
    schema_version: int = LEGACY_SCHEMA_VERSION,
    catalog_missing: Sequence[str] | None = None,
    created_at: str = "2026-12-01T00:00:00Z",
) -> None:
    """Write the legacy ``meta.json`` of a published version."""
    payload: dict[str, Any] = {
        "version": storage_dir.name,
        "signature": "library_search",
        "provider": "library_search",
        "schema_version": schema_version,
        "layout": "flat",
        "state": "published",
        "readiness_verified": True,
        "created_at": created_at,
    }
    if catalog_missing is not None:
        payload["catalog_missing"] = sorted({str(key) for key in catalog_missing})
    storage_dir.mkdir(parents=True, exist_ok=True)
    (storage_dir / "meta.json").write_text(json.dumps(payload), encoding="utf-8")
