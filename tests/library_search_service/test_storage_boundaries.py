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
    assert [(row["chunk_id"], row["match_stage"], row["content"]) for row in rows] == [
        (1, "OR", text)
    ]


def test_unicode_token_disagreement_uses_text_scoring(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    with sqlite3.connect(path) as connection:
        # unicode61's default removes only simple Latin diacritics; Python NFD also
        # decomposes this letter, so vocabulary emulation must fall back to text.
        connection.execute("UPDATE chunks_fts SET search_text='ộ' WHERE rowid=1")
        connection.execute("UPDATE chunks SET content='ộ' WHERE id=1")
    rows = fulltext.search_database(path, "ộ", top_k=2, bm25_b=0.75)
    assert [row["chunk_id"] for row in rows] == [1]
    assert rows[0]["score"] > 0


def test_sqlite_aggregate_policy_falls_back_to_row_postings(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    expected = fulltext.search_database(path, "numbers", top_k=5, bm25_b=0.75)
    # Deny SQLite's aggregate optimization on a cache-aware connection. The
    # scorer must fall back to row-wise postings and return the same results.
    connection = fulltext.connect_database(path, read_only=True)
    try:

        def authorize(action, first, second, schema, trigger):
            if action == sqlite3.SQLITE_FUNCTION and second == "group_concat":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        assert fulltext.search_connection(connection, "numbers", top_k=5, bm25_b=0.75) == expected
    finally:
        connection.close()


def test_sqlite_vocabulary_policy_falls_back_to_text(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    expected = fulltext.search_database(path, "2.41", top_k=5, bm25_b=0.75)
    with sqlite3.connect(path) as connection:

        def authorize(action, first, second, schema, trigger):
            return (
                sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_CREATE_VTABLE else sqlite3.SQLITE_OK
            )

        connection.set_authorizer(authorize)
        assert fulltext.search_connection(connection, "2.41", top_k=5, bm25_b=0.75) == expected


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
        schema_version="lib.search.v1",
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
