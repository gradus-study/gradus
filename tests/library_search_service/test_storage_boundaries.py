"""Observable full-text behavior using SQLite data and connection policies."""

from pathlib import Path
import sqlite3

import pytest

from library_search_service.contracts import KeywordQuery, SearchRequest
from library_search_service.storage import fulltext, recall
from library_search_service.storage.library import LibraryRegistry, LibraryStore
from library_search_service.storage.tokenizer import fts_expression, tokenize
from tests.library_search_service.test_fulltext import database


def test_connection_rejects_memory_journal_and_corrupt_file(tmp_path):
    with pytest.raises(fulltext.FtsStorageError, match="Could not enable SQLite rollback"):
        fulltext.connect_database(Path(":memory:"))
    path = tmp_path / "corrupt.sqlite3"
    path.write_bytes(b"synthetic invalid SQLite file")
    with pytest.raises(fulltext.FtsStorageError, match="Could not open fulltext_index"):
        fulltext.connect_database(path, read_only=True)


@pytest.mark.parametrize("query,limit", [("", 5), ("word", 0)])
def test_open_connection_empty_search_does_not_require_schema(tmp_path, query, limit):
    with sqlite3.connect(tmp_path / "empty.sqlite3") as connection:
        assert fulltext.search_connection(connection, query, top_k=limit) == []


def test_missing_hydration_row_is_omitted_and_invalid_blocks_become_empty(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    with sqlite3.connect(path) as connection:
        connection.execute("DELETE FROM chunks WHERE id=1")
        connection.execute("UPDATE chunks SET block_ids='invalid json' WHERE id=2")
    rows = fulltext.search_database(path, "2.41", top_k=10)
    assert [row["chunk_id"] for row in rows] == [2, 3, 7]
    assert 1 not in [row["chunk_id"] for row in rows]
    assert rows[0]["block_ids"] == []


@pytest.mark.parametrize(
    "text,query",
    [("berry box dish church buzz case", "berries boxes dishes churches buzzes cases")],
)
def test_plural_queries_match_singular_index_terms(tmp_path, text, query):
    path = tmp_path / "index.sqlite3"
    database(path)
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE chunks SET content=?,search_view=? WHERE id=1", (text, text))
        connection.execute("UPDATE chunks_fts SET search_text=? WHERE rowid=1", (text,))
    rows = fulltext.search_database(path, query, top_k=1)
    assert [(row["chunk_id"], row["content"]) for row in rows] == [(1, text)]


def test_unicode_token_matches_with_fts5_bm25(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE chunks_fts SET search_text='ộ' WHERE rowid=1")
        connection.execute("UPDATE chunks SET content='ộ' WHERE id=1")
    rows = fulltext.search_database(path, "ộ", top_k=2)
    assert [row["chunk_id"] for row in rows] == [1]
    assert rows[0]["score"] > 0


def test_recall_rejects_broken_schema_without_disclosing_storage_path(tmp_path):
    store = LibraryStore.open(tmp_path, "broken")
    with store.transaction() as connection:
        connection.execute("DROP TABLE chunks")
    store.close()
    with pytest.raises(recall.StorageUnavailable, match=r"^Library storage is unavailable\.$"):
        recall.read_passages(LibraryRegistry(tmp_path), ["broken"], ["passage"])


def test_disjoint_document_scope_and_no_keyword_matches_return_empty(tmp_path):
    store = LibraryStore.open(tmp_path, "empty")
    store.close()
    request = SearchRequest(
        schema_version="lib.search.v2",
        library_ids=["empty"],
        document_keys=["allowed"],
        limit=5,
        plan={
            "question": "word",
            "keyword_queries": [{"query": "word", "lane": "test", "document_keys": ["other"]}],
        },
    )
    registry = LibraryRegistry(tmp_path)
    assert recall.keyword(registry, "empty", request.plan.keyword_queries[0], request) == []
    assert recall.keyword(registry, "empty", KeywordQuery(query="word", lane="test"), request) == []


def test_query_tokenizer_normalizes_plural_families_and_empty_expressions():
    assert tokenize("berries boxes dishes churches buzzes") == [
        "berry",
        "box",
        "dish",
        "church",
        "buzz",
    ]
    assert fts_expression([]) == ""


def test_open_existing_empty_store_refuses_to_reinitialize_schema(tmp_path):
    path = tmp_path / "truncated.sqlite3"
    path.write_bytes(b"")
    with pytest.raises(sqlite3.DatabaseError, match="empty"):
        LibraryStore.open(tmp_path, "truncated", create=False)
    assert path.stat().st_size == 0


def test_open_existing_store_truncated_after_initial_check_refuses_to_reinitialize(
    tmp_path, monkeypatch
):
    from library_search_service.storage import library

    store = LibraryStore.open(tmp_path, "raced")
    store.close()
    path = tmp_path / "raced.sqlite3"
    real_check = library._require_existing_schema
    calls = 0

    def check_then_truncate_after_first(connection):
        nonlocal calls
        calls += 1
        real_check(connection)
        if calls == 1:
            path.write_bytes(b"")

    monkeypatch.setattr(library, "_require_existing_schema", check_then_truncate_after_first)
    with pytest.raises(sqlite3.DatabaseError, match="empty"):
        LibraryStore.open(tmp_path, "raced", create=False)
    assert calls == 1
    assert path.stat().st_size == 0


def test_open_existing_store_truncated_before_storage_tables_refuses_to_reinitialize(
    tmp_path, monkeypatch
):
    from library_search_service.storage import library

    store = LibraryStore.open(tmp_path, "raced-storage")
    store.close()
    path = tmp_path / "raced-storage.sqlite3"
    real_ensure_storage = library._ensure_storage_tables

    def truncate_then_ensure_storage(connection, *, require_existing):
        path.write_bytes(b"")
        return real_ensure_storage(connection, require_existing=require_existing)

    monkeypatch.setattr(library, "_ensure_storage_tables", truncate_then_ensure_storage)
    with pytest.raises(sqlite3.DatabaseError, match="empty"):
        LibraryStore.open(tmp_path, "raced-storage", create=False)
    assert path.stat().st_size == 0
