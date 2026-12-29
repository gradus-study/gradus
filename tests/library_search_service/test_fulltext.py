"""SQLite FTS5 native bm25() behavior against a small synthetic full-text database."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from library_search_service.storage import fulltext
from library_search_service.storage.tokenizer import fts_expression, tokenize

TEXTS = [
    "see 2.41 and x-2 then 41 apart",
    "item 2.41 alone",
    "2 41 split tokens",
    "unrelated words only here",
    "more 41 numbers 2.5 and 3.41",
    "filler filler words",
    "x-2 and 2.41 and 41.2",
]


def database(path):
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE chunks (
            id INTEGER PRIMARY KEY, document_key TEXT NOT NULL, source_digest TEXT NOT NULL,
            file_name TEXT NOT NULL, page_index INTEGER, page INTEGER, page_label TEXT,
            section TEXT, locator_kind TEXT NOT NULL, content TEXT NOT NULL,
            search_view TEXT NOT NULL, block_ids TEXT NOT NULL DEFAULT '[]', page_source TEXT,
            alignment_score REAL, alignment_method TEXT, reference_text NOT NULL DEFAULT ''
        );
        CREATE VIRTUAL TABLE chunks_fts USING fts5(
            search_text, document_key UNINDEXED, tokenize='unicode61'
        );
        """
    )
    for index, text in enumerate(TEXTS, 1):
        document = "first" if index < 4 else "second"
        connection.execute(
            """INSERT INTO chunks(
                   id, document_key, source_digest, file_name, page_index,
                   locator_kind, content, search_view
               ) VALUES (?, ?, 'digest', ?, ?, 'section', ?, ?)""",
            (index, document, document, index, text, text),
        )
        connection.execute(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
            (index, text, document),
        )
    connection.execute("PRAGMA user_version=9")
    connection.commit()
    connection.close()


def builtin(path, query, limit):
    connection = sqlite3.connect(path)
    tokens = tokenize(query)
    hits = [
        (int(row_id), round(-float(score), 6))
        for row_id, score in connection.execute(
            "SELECT rowid, bm25(chunks_fts) FROM chunks_fts WHERE chunks_fts MATCH ? "
            "ORDER BY 2 ASC, rowid ASC LIMIT ?",
            (fts_expression(tokens, any_term=True), limit),
        )
    ]
    connection.close()
    return hits


@pytest.mark.parametrize("query", ["2.41", "x-2 41", "2.41 numbers", "words 2"])
def test_single_or_query_and_weighted_bm25_match_builtin(tmp_path, query):
    path = tmp_path / "index.sqlite3"
    database(path)
    rows = fulltext.search_database(path, query, top_k=5)
    assert [(row["chunk_id"], row["score"]) for row in rows] == builtin(path, query, 5)
    assert all("match_stage" not in row for row in rows)
    weighted = fulltext.search_database(path, query, top_k=5, doc_weights={"first": 2.0})
    assert all(row["doc_weight"] in {1.0, 2.0} for row in weighted)
    assert all(row["bm25_raw"] is not None for row in weighted)
    for row in weighted:
        assert row["score"] == pytest.approx(row["bm25_raw"] * row["doc_weight"], abs=1e-5)


def test_multi_term_query_runs_single_or_query_ranked_by_bm25(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    statements: list[tuple[str, tuple]] = []

    class RecordingConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            statements.append((sql, tuple(parameters)))
            return super().execute(sql, parameters)

    connection = sqlite3.connect(path, factory=RecordingConnection)
    try:
        rows = fulltext.search_connection(connection, "2.41 x-2 41", top_k=5)
    finally:
        connection.close()

    match_calls = [(sql, params) for sql, params in statements if "MATCH ?" in sql]
    assert len(match_calls) == 1
    assert match_calls[0][1][0] == '"2.41" OR "x-2" OR "41"'
    # Row 7 contains all three terms; rows matching fewer terms follow with lower BM25 scores.
    assert rows[0]["chunk_id"] == 7
    assert any(row["chunk_id"] in {2, 5} for row in rows)
    assert all("match_stage" not in row for row in rows)
    scores = [row["score"] for row in rows]
    assert scores == sorted(scores, reverse=True)


def test_doc_weights_reorder_in_sql_before_limit(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    unweighted = fulltext.search_database(path, "2.41", top_k=5)
    assert len(unweighted) >= 2
    top_doc = unweighted[0]["document_key"]
    other_doc = next(row["document_key"] for row in unweighted if row["document_key"] != top_doc)
    other_id = next(row["chunk_id"] for row in unweighted if row["document_key"] == other_doc)

    boosted = fulltext.search_database(path, "2.41", top_k=1, doc_weights={other_doc: 100.0})
    assert len(boosted) == 1
    assert boosted[0]["chunk_id"] == other_id
    assert boosted[0]["doc_weight"] == 100.0
    assert boosted[0]["score"] > unweighted[0]["score"]


def test_exclusions_apply_in_sql_before_limit(tmp_path):
    path = tmp_path / "index.sqlite3"
    database(path)
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE chunks SET page_index=NULL WHERE id=1")

    baseline = fulltext.search_database(path, "41", top_k=5)
    assert len(baseline) >= 4
    excluded_top_two = {baseline[0]["chunk_id"], baseline[1]["chunk_id"]}

    after_chunk_exclude = fulltext.search_database(
        path, "41", top_k=2, excluded_chunk_ids=excluded_top_two
    )
    assert len(after_chunk_exclude) == 2
    assert {row["chunk_id"] for row in after_chunk_exclude}.isdisjoint(excluded_top_two)

    after_doc_exclude = fulltext.search_database(path, "41", top_k=2, excluded_documents=["first"])
    assert len(after_doc_exclude) == 2
    assert all(row["document_key"] == "second" for row in after_doc_exclude)

    scoped = fulltext.search_database(path, "41", top_k=2, document_keys=["first"])
    assert len(scoped) == 2
    assert all(row["document_key"] == "first" for row in scoped)

    # Row 1 has page_index=NULL, row 2 has page_index=2; excluding (1, 3) on "first"
    # must drop both rows 1 and 2 before LIMIT.
    page_excluded = fulltext.search_database(
        path, "41", top_k=2, excluded_pages={"first": [(1, 3)]}
    )
    assert len(page_excluded) == 2
    assert {row["chunk_id"] for row in page_excluded}.isdisjoint({1, 2})

    # Empty range lists are ignored cleanly.
    page_noop = fulltext.search_database(path, "41", top_k=2, excluded_pages={"first": []})
    assert [row["chunk_id"] for row in page_noop] == [row["chunk_id"] for row in baseline[:2]]

    page_bounded = fulltext.search_database(
        path,
        "41",
        top_k=5,
        page_document_key="second",
        page_index_start=5,
        page_index_end=7,
    )
    assert page_bounded
    assert all(
        row["document_key"] == "second" and 5 <= row["page_index"] <= 7 for row in page_bounded
    )

    page_doc_only = fulltext.search_database(path, "41", top_k=5, page_document_key="second")
    assert page_doc_only
    assert all(row["document_key"] == "second" for row in page_doc_only)


def test_bm25_cache_and_python_scorer_removed():
    assert not (Path(fulltext.__file__).parent / "bm25_cache.py").exists()
    for removed in ("Bm25Scorer", "_varint", "_unicode61_tokens", "bm25_b_from_env"):
        assert not hasattr(fulltext, removed)


def test_fulltext_connection_and_empty_boundaries(tmp_path):
    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(fulltext.FtsStorageError, match="Could not open"):
        fulltext.connect_database(missing, read_only=True)
    path = tmp_path / "index.sqlite3"
    database(path)
    with fulltext.connect_database(path) as writable:
        assert writable.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    connection = fulltext.connect_database(path, read_only=True, immutable=True)
    connection.close()
    with sqlite3.connect(path) as writable:
        writable.execute("PRAGMA user_version=8")
    with fulltext.connect_database(path, read_only=True) as connection:
        with pytest.raises(fulltext.FtsStorageError, match="incompatible"):
            fulltext.assert_current_schema(connection)
    assert fulltext.search_database(path, "", top_k=5) == []
    assert fulltext.search_database(path, "absent", top_k=0) == []
    with fulltext.connect_database(path, read_only=True) as connection:
        assert fulltext.search_connection(connection, "absent", top_k=5) == []
    assert (
        fulltext._passage(
            (
                1,
                "file",
                "doc",
                "digest",
                None,
                None,
                None,
                None,
                "section",
                "x",
                "{}",
                None,
                None,
                None,
                "",
            )
        )["block_ids"]
        == []
    )
    assert fulltext._snippet("no match", ["absent"]) == "no match"
