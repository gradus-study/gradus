from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import numpy as np

from deeptutor.services.rag.hybrid import index as dense_index
from deeptutor.services.rag.hybrid import recall
from deeptutor.services.rag.pipelines.library_search.document_language import (
    document_language,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope


def _database(directory: Path, books: dict[str, list[str]]) -> None:
    directory.mkdir()
    connection = storage.create_database(storage.database_path(directory))
    for document_key, contents in books.items():
        storage.replace_document(
            connection,
            document_key=document_key,
            chunks=[
                {
                    "document_key": document_key,
                    "source_digest": f"digest-{document_key}",
                    "file_name": document_key,
                    "page_index": index,
                    "page": index + 1,
                    "locator_kind": "page",
                    "content": content,
                }
                for index, content in enumerate(contents)
            ],
        )
    connection.commit()
    connection.close()


def test_book_languages_reads_content_only_on_cache_miss(tmp_path, monkeypatch):
    directory = tmp_path / "synthetic-kb"
    books = {
        "zh.md": ["矩阵的秩", "线性空间", "特征值"],
        "en.md": ["eigenvalue", "linear algebra", "vector space"],
        "mixed.md": ["矩阵", "linear algebra"],
    }
    _database(directory, books)
    pipeline = SimpleNamespace(_document_languages={})
    real_connect = storage.connect_database
    statements = []

    def traced_connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(storage, "connect_database", traced_connect)

    async def inline_to_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(recall.asyncio, "to_thread", inline_to_thread)
    keys = list(books)
    expected = tuple(
        dict.fromkeys(
            language
            for language in map(document_language, books.values())
            if language in {"zh", "en"}
        )
    )

    assert asyncio.run(recall.book_languages(pipeline, directory, keys)) == expected
    content_selects_after_miss = [
        statement for statement in statements if "SELECT content FROM chunks" in statement
    ]
    assert len(content_selects_after_miss) == len(books)

    statements.clear()
    assert asyncio.run(recall.book_languages(pipeline, directory, keys)) == expected
    assert not any("SELECT content FROM chunks" in statement for statement in statements)
    assert sum("SELECT source_digest FROM chunks" in statement for statement in statements) == len(
        books
    )


class _OrderedDense:
    ntotal = 220

    def search(self, _query, count):
        return np.zeros((1, count)), np.arange(count, dtype=np.int64).reshape(1, -1)


class _LargeOrderedDense:
    ntotal = 2000

    def search(self, _query, count):
        return np.zeros((1, count)), np.arange(count, dtype=np.int64).reshape(1, -1)


def test_dense_expansion_matches_scoped_order_and_hydrates_only_new_rows(tmp_path, monkeypatch):
    directory = tmp_path / "synthetic-dense"
    books = {
        "out-of-scope.md": [f"out of scope chunk {index}" for index in range(217)],
        "selected.md": ["selected excluded", "selected second", "selected third"],
    }
    _database(directory, books)
    database = storage.connect_database(storage.database_path(directory), read_only=True)
    ids_by_document = {
        key: [
            row[0]
            for row in database.execute(
                "SELECT id FROM chunks WHERE document_key=? ORDER BY id", (key,)
            )
        ]
        for key in books
    }
    database.close()
    selected_ids = ids_by_document["selected.md"]
    all_ids = ids_by_document["out-of-scope.md"] + selected_ids
    dense = dense_index.DenseIndex(_OrderedDense(), np.array(all_ids), directory)
    scope = RowScope(exclude_pages={"selected.md": ((0, 0),)})
    old_rows = dense_index.hydrate(directory, all_ids)
    expected = [
        row for row in old_rows if row["document_key"] == "selected.md" and not scope.blocks(row)
    ][:2]
    hydrated = []
    original_row = storage.AdjacentChunkReader._row

    def track_row(row, anchor_index, side):
        hydrated.append(row[0])
        return original_row(row, anchor_index, side)

    monkeypatch.setattr(storage.AdjacentChunkReader, "_row", staticmethod(track_row))
    results = dense.search(
        np.ones((1, dense_index.DIMENSIONS), dtype=np.float32),
        keep=lambda row: row["document_key"] == "selected.md" and not scope.blocks(row),
        top_k=2,
        document_keys=["selected.md"],
        row_scope=scope,
    )

    assert [(row["chunk_id"], row["content"]) for row in results] == [
        (row["chunk_id"], row["content"]) for row in expected
    ]
    assert hydrated == selected_ids[1:]
    assert len(hydrated) == len(set(hydrated))


def test_dense_scope_stays_under_sqlite_variable_limit(tmp_path, monkeypatch):
    directory = tmp_path / "large-synthetic-dense"
    outside = {
        f"outside-{book:02d}.md": [f"outside {book} chunk {row}" for row in range(20)]
        for book in range(50)
    }
    selected = {
        f"selected-{book:02d}.md": [f"selected {book} chunk {row}" for row in range(20)]
        for book in range(50)
    }
    _database(directory, outside | selected)
    database = storage.connect_database(storage.database_path(directory), read_only=True)
    all_ids = [row[0] for row in database.execute("SELECT id FROM chunks ORDER BY id")]
    old_rows = dense_index.hydrate(directory, all_ids)
    database.close()

    document_keys = list(selected)
    excluded_pages: dict[str, tuple[tuple[int, int], ...]] = {}
    for exclusion in range(64):
        document_key = document_keys[exclusion % len(document_keys)]
        page_index = exclusion // len(document_keys)
        excluded_pages[document_key] = (
            *excluded_pages.get(document_key, ()),
            (page_index, page_index),
        )
    row_scope = RowScope(exclude_pages=excluded_pages)

    def keep(row):
        return row["document_key"] in document_keys and not row_scope.blocks(row)

    expected = [row for row in old_rows if keep(row)][:500]
    dense = dense_index.DenseIndex(_LargeOrderedDense(), np.array(all_ids), directory)

    real_connect = storage.connect_database

    def limited_connect(*args, **kwargs):
        connection = real_connect(*args, **kwargs)
        connection.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)
        assert connection.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER) == 999
        return connection

    monkeypatch.setattr(storage, "connect_database", limited_connect)
    results = dense.search(
        np.ones((1, dense_index.DIMENSIONS), dtype=np.float32),
        keep=keep,
        top_k=500,
        document_keys=document_keys,
        row_scope=row_scope,
    )

    assert [(row["chunk_id"], row["content"]) for row in results] == [
        (row["chunk_id"], row["content"]) for row in expected
    ]
