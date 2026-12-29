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


def test_stopword_filtering_skips_function_words_and_preserves_top_k_relevance(tmp_path):
    """Stopwords are dropped from OR queries unless none remain; disabling hits distractors."""
    path = tmp_path / "stopwords.sqlite3"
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
    corpus = [
        (1, "the derivative of a continuous function defines the slope"),
        (2, "eigenvalue and eigenvector of a square matrix"),
        (3, "conservation of momentum in an elastic collision"),
    ]
    # Add stopword-only distractor passages that match unfiltered OR queries.
    for idx in range(4, 24):
        corpus.append((idx, "what is the of a in to and for that with on as by"))
    for row_id, text in corpus:
        connection.execute(
            """INSERT INTO chunks(
                   id, document_key, source_digest, file_name, page_index,
                   locator_kind, content, search_view
               ) VALUES (?, 'doc', 'digest', 'doc.pdf', ?, 'section', ?, ?)""",
            (row_id, row_id, text, text),
        )
        connection.execute(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, 'doc')",
            (row_id, " ".join(tokenize(text))),
        )
    connection.execute("PRAGMA user_version=9")
    connection.commit()
    connection.close()

    class RecordingConnection(sqlite3.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.match_expressions: list[str] = []

        def execute(self, sql, parameters=()):
            if "MATCH ?" in sql and parameters:
                self.match_expressions.append(parameters[0])
            return super().execute(sql, parameters)

    labeled = [
        ("what is the derivative of a function", 1),
        ("how do you find the eigenvalue of a matrix", 2),
        ("what is the conservation of momentum in a collision", 3),
    ]
    recorder = sqlite3.connect(path, factory=RecordingConnection)
    try:
        for question, expected_id in labeled:
            filtered_hits = fulltext.search_connection(recorder, question, top_k=10)
            assert [row["chunk_id"] for row in filtered_hits] == [expected_id]
            expr = recorder.match_expressions[-1]
            for stopword in ('"what"', '"is"', '"the"', '"of"', '"a"', '"in"'):
                assert stopword not in expr

            # Break-it check: without stopword filtering, the OR query matches all
            # stopword-only distractor passages as well.
            unfiltered_hits = fulltext.search_connection(
                recorder, question, top_k=10, strip_stopwords=False
            )
            assert len(unfiltered_hits) == 10
            assert unfiltered_hits[0]["chunk_id"] == expected_id
            assert '"the"' in recorder.match_expressions[-1]

        # All-stopword queries fall back to original tokens instead of returning empty.
        fallback_hits = fulltext.search_connection(recorder, "what is the", top_k=5)
        assert len(fallback_hits) == 5
        assert '"what"' in recorder.match_expressions[-1]
    finally:
        recorder.close()


def test_academic_identifiers_preserved_in_ranking_and_snippets(tmp_path):
    """Uppercase academic identifiers (vitamin A, matrix I, NOT gate) survive stopword filtering."""
    path = tmp_path / "identifiers.sqlite3"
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
    rows = [
        (1, "vitamin A deficiency impairs vision"),
        (2, "vitamin B complex supports metabolism"),
        (3, "matrix I is the identity matrix in linear algebra"),
        (4, "matrix J is an all-ones matrix in linear algebra"),
        (5, "NOT gate inverts the binary input signal"),
        (6, "XOR gate outputs true when inputs differ"),
        (7, "维生素 A 缺乏会影响视力"),
        (8, "维生素 B 参与新陈代谢"),
        (9, "矩阵 I 是线性代数中的单位矩阵"),
        (10, "矩阵 J 是全一矩阵"),
        (11, "逻辑 NOT 门 把输入信号取反"),
        (12, "逻辑 XOR 门 在输入不同时输出真"),
    ]
    for row_id, text in rows:
        connection.execute(
            """INSERT INTO chunks(
                   id, document_key, source_digest, file_name, page_index,
                   locator_kind, content, search_view
               ) VALUES (?, 'doc', 'digest', 'doc.pdf', ?, 'section', ?, ?)""",
            (row_id, row_id, text, text),
        )
        connection.execute(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, 'doc')",
            (row_id, " ".join(tokenize(text))),
        )
    connection.execute("PRAGMA user_version=9")
    connection.commit()
    connection.close()

    for query, expected_id, competing_id, identifier in [
        ("vitamin A", 1, 2, "vitamin A"),
        ("matrix I", 3, 4, "matrix I"),
        ("NOT gate", 5, 6, "NOT gate"),
        ("维生素 A", 7, 8, "维生素 A"),
        ("矩阵 I", 9, 10, "矩阵 I"),
        ("NOT 门", 11, 12, "NOT 门"),
    ]:
        hits = fulltext.search_database(path, query, top_k=5)
        assert hits[0]["chunk_id"] == expected_id
        assert hits[0]["score"] > next(h["score"] for h in hits if h["chunk_id"] == competing_id)
        assert identifier in hits[0]["snippet"]


def _build_large_fixture(path: Path, count: int = 1050) -> None:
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
    rows = []
    for idx in range(1, count + 1):
        if idx == 1:
            doc, text = "doc-target", "matrix introduction chapter overview"
        elif idx == 2:
            doc, text = "doc-other", "eigenvalue spectrum decomposition theorem"
        elif idx == 3:
            doc, text = "doc-both", "matrix eigenvalue computation method"
        elif idx <= 400:
            doc, text = "doc-bulk-a", "alpha beta matrix gamma delta"
        elif idx <= 700:
            doc, text = "doc-bulk-b", "alpha beta gamma delta theta"
        else:
            doc, text = "doc-bulk-c", "alpha beta epsilon zeta theta"
        rows.append((idx, doc, doc, idx, text, text))
    connection.executemany(
        """INSERT INTO chunks(
               id, document_key, source_digest, file_name, page_index,
               locator_kind, content, search_view
           ) VALUES (?, ?, 'digest', ?, ?, 'section', ?, ?)""",
        rows,
    )
    connection.executemany(
        "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
        [(row_id, " ".join(tokenize(text)), doc) for row_id, doc, _, _, text, _ in rows],
    )
    connection.execute("PRAGMA user_version=9")
    connection.commit()
    connection.close()


def test_large_corpus_and_first_df_prune_and_scoped_retry(tmp_path, monkeypatch):
    """Exercise AND-first, constant DF pruning, all-high-DF fallback, and scoped retry."""
    path = tmp_path / "large.sqlite3"
    _build_large_fixture(path, count=1050)
    monkeypatch.setattr(fulltext, "OR_FALLBACK_MAX_DF", 10)

    # AND-first hits the passage containing both terms before OR fallback.
    and_hits = fulltext.search_database(path, "matrix eigenvalue", top_k=1)
    assert [row["chunk_id"] for row in and_hits] == [3]

    # When AND yields fewer than top_k, OR keeps low-DF 'eigenvalue' (df=2) first, then fills
    # remaining slots from the bounded common-term pool.
    pruned_hits = fulltext.search_database(path, "matrix eigenvalue", top_k=3)
    assert [row["chunk_id"] for row in pruned_hits][:2] == [3, 2]
    assert len(pruned_hits) == 3

    filled_hits = fulltext.search_database(path, "matrix eigenvalue", top_k=5)
    assert [row["chunk_id"] for row in filled_hits][:2] == [3, 2]
    assert len(filled_hits) == 5

    # Heavily downweighted docs must not receive preferential recovery over unweighted hits.
    downweighted_hits = fulltext.search_database(
        path, "matrix eigenvalue", top_k=3, doc_weights={"doc-bulk-a": 0.01}
    )
    assert [row["chunk_id"] for row in downweighted_hits] == [3, 2, 1]

    # Zero-valued page bounds must be recognized as an active scope.
    assert fulltext._has_active_scope({"page_index_start": 0, "page_index_end": 0})
    assert not fulltext._has_active_scope({"page_index_start": None, "page_index_end": None})

    # Mixed-DF pruning with doc_weights still scores boosted docs against pruned high-DF terms.
    mixed_weighted_hits = fulltext.search_database(
        path, "matrix eigenvalue", top_k=3, doc_weights={"doc-target": 5.0}
    )
    assert 1 in [row["chunk_id"] for row in mixed_weighted_hits]
    assert next(r for r in mixed_weighted_hits if r["chunk_id"] == 1)["doc_weight"] == 5.0

    # Same weighted merge holds even when an active scope/exclusion filter fills top_k.
    scoped_weighted_hits = fulltext.search_database(
        path,
        "matrix eigenvalue",
        top_k=1,
        excluded_chunk_ids={3},
        doc_weights={"doc-target": 20.0},
    )
    assert [row["chunk_id"] for row in scoped_weighted_hits] == [1]
    assert scoped_weighted_hits[0]["doc_weight"] == 20.0

    # With an active document scope containing only high-DF 'matrix', scope-aware retry recovers it.
    scoped_hits = fulltext.search_database(
        path, "matrix eigenvalue", top_k=3, document_keys=["doc-target"]
    )
    assert [row["chunk_id"] for row in scoped_hits] == [1]

    # When ALL query terms exceed OR_FALLBACK_MAX_DF, use bounded pair-AND then bounded OR cap.
    monkeypatch.setattr(fulltext, "OR_FALLBACK_CANDIDATE_CAP", 50)
    pair_hits = fulltext.search_database(path, "alpha beta", top_k=5)
    assert len(pair_hits) == 5
    disjoint_hits = fulltext.search_database(path, "gamma epsilon", top_k=5)
    assert len(disjoint_hits) == 5

    # Weighted disjoint all-high-DF queries stay bounded and retain boosted high-rowid docs.
    weighted_hits = fulltext.search_database(
        path, "gamma epsilon", top_k=5, doc_weights={"doc-bulk-c": 5.0}
    )
    assert len(weighted_hits) == 5
    assert all(row["document_key"] == "doc-bulk-c" for row in weighted_hits)
    assert all(row["doc_weight"] == 5.0 for row in weighted_hits)

    # A lower-rowid, lower-weight doc must not exhaust the budget for a higher-weight doc.
    multi_weighted_hits = fulltext.search_database(
        path, "gamma epsilon", top_k=5, doc_weights={"doc-bulk-a": 1.1, "doc-bulk-c": 5.0}
    )
    assert len(multi_weighted_hits) == 5
    assert all(row["document_key"] == "doc-bulk-c" for row in multi_weighted_hits)
    assert all(row["doc_weight"] == 5.0 for row in multi_weighted_hits)

    # Heavily downweighted docs must not crowd out unweighted docs in bounded OR fallback.
    downweighted_bounded = fulltext.search_database(
        path, "gamma epsilon", top_k=5, doc_weights={"doc-bulk-a": 0.01}
    )
    assert len(downweighted_bounded) == 5
    assert all(row["document_key"] in {"doc-bulk-b", "doc-bulk-c"} for row in downweighted_bounded)

    # Near-neutral downweighting must not act as a hard exclusion against rarer matches.
    monkeypatch.setattr(fulltext, "OR_FALLBACK_CANDIDATE_CAP", 1000)
    near_neutral_hits = fulltext.search_database(
        path, "gamma epsilon", top_k=5, doc_weights={"doc-bulk-c": 0.99}
    )
    assert len(near_neutral_hits) == 5
    assert all(row["document_key"] == "doc-bulk-c" for row in near_neutral_hits)
    monkeypatch.setattr(fulltext, "OR_FALLBACK_CANDIDATE_CAP", 50)

    # Same per-document budget applies on the mixed-DF weighted merge path.
    mixed_multi_hits = fulltext.search_database(
        path,
        "gamma epsilon eigenvalue",
        top_k=5,
        doc_weights={"doc-bulk-a": 1.1, "doc-bulk-c": 5.0},
    )
    assert any(
        row["document_key"] == "doc-bulk-c" and row["doc_weight"] == 5.0 for row in mixed_multi_hits
    )

    # Adjacent-pair recovery fills top_k without reaching the OR fallback.
    seen_expressions: list[str] = []
    real_bounded = fulltext._bounded_or_candidates

    def spy_bounded(connection, expression, **kwargs):
        seen_expressions.append(expression)
        return real_bounded(connection, expression, **kwargs)

    monkeypatch.setattr(fulltext, "_bounded_or_candidates", spy_bounded)
    # Full AND of alpha+gamma+epsilon is empty, but adjacent pair alpha+gamma matches doc-bulk-a.
    recovery_hits = fulltext.search_database(path, "alpha gamma epsilon", top_k=5)
    assert len(recovery_hits) == 5
    assert seen_expressions == ['"alpha" AND "gamma"']


def test_sparse_ids_do_not_trigger_large_corpus_path(tmp_path):
    """Live row count (not max(id)) controls the large-corpus threshold."""
    path = tmp_path / "sparse.sqlite3"
    database(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            """INSERT INTO chunks(
                   id, document_key, source_digest, file_name, page_index,
                   locator_kind, content, search_view
               ) VALUES (5000, 'sparse', 'digest', 'sparse.pdf', 1, 'section', 'alpha beta', 'alpha beta')"""
        )
        connection.execute(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (5000, 'alpha beta', 'sparse')"
        )
        connection.commit()

    statements: list[str] = []

    class RecordingConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            statements.append(sql)
            return super().execute(sql, parameters)

    conn = sqlite3.connect(path, factory=RecordingConnection)
    try:
        hits = fulltext.search_connection(conn, "alpha 2.41", top_k=5)
    finally:
        conn.close()
    assert hits
    match_calls = [sql for sql in statements if "MATCH ?" in sql]
    assert len(match_calls) == 1
