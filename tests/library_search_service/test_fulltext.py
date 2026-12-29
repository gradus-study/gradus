"""Unchanged BM25 behavior against a small synthetic full-text database."""

from __future__ import annotations

from pathlib import Path
import sqlite3

import numpy as np
import pytest

from library_search_service.storage import fulltext
from library_search_service.storage.bm25_cache import (
    IndexConnection,
    IndexVersion,
    Postings,
    VocabularyCache,
)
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
            alignment_score REAL, alignment_method TEXT, reference_text TEXT NOT NULL DEFAULT ''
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
                   id, document_key, source_digest, file_name, locator_kind, content, search_view
               ) VALUES (?, ?, 'digest', ?, 'section', ?, ?)""",
            (index, document, document, text, text),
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
    hits = []
    for expression in (fts_expression(tokens), fts_expression(tokens, any_term=True)):
        existing = {row_id for row_id, _score in hits}
        for row_id, score in connection.execute(
            "SELECT rowid, bm25(chunks_fts) FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY 2",
            (expression,),
        ):
            if len(hits) >= limit:
                break
            if row_id not in existing:
                hits.append((int(row_id), round(-float(score), 6)))
    connection.close()
    return hits


@pytest.mark.parametrize("query", ["2.41", "x-2 41", "2.41 numbers", "words 2"])
def test_and_first_or_fill_and_weighted_bm25_match_existing_scorer(tmp_path, query):
    path = tmp_path / "index.sqlite3"
    database(path)
    rows = fulltext.search_database(path, query, top_k=5, bm25_b=0.75)
    assert [(row["chunk_id"], row["score"]) for row in rows] == builtin(path, query, 5)
    weighted = fulltext.search_database(
        path, query, top_k=5, bm25_b=0.75, doc_weights={"first": 2.0}
    )
    assert all(row["doc_weight"] in {1.0, 2.0} for row in weighted)
    assert all(row["bm25_raw"] is not None for row in weighted)
    assert [row["match_stage"] for row in rows] == sorted(
        [row["match_stage"] for row in rows], key=lambda value: value != "AND"
    )


def test_row_text_fallback_and_bm25_operator_default(tmp_path, monkeypatch):
    path = tmp_path / "index.sqlite3"
    database(path)
    expected = fulltext.search_database(path, "2.41 numbers", top_k=5, bm25_b=0.3)
    monkeypatch.setattr(fulltext.Bm25Scorer, "_vocab_frequencies", lambda _self: None)
    assert fulltext.search_database(path, "2.41 numbers", top_k=5, bm25_b=0.3) == expected
    monkeypatch.setenv(fulltext.BM25_B_ENV, "0.75")
    rows = fulltext.search_database(path, "2.41 numbers", top_k=5)
    assert [(row["chunk_id"], row["score"]) for row in rows] == builtin(path, "2.41 numbers", 5)


def test_cache_postings_are_immutable_and_budgeted():
    postings = Postings.from_counts({8: 2, 2: 3})
    assert list(postings) == [2, 8]
    assert postings[8] == 2
    with pytest.raises(KeyError):
        _ = postings[7]
    assert postings.gather(np.array([2, 4, 8])).tolist() == [3.0, 0.0, 2.0]
    assert Postings.from_counts({}).gather(np.array([2])).tolist() == [0.0]
    cache = VocabularyCache(max_indexes=2, max_terms=1, max_bytes=64)
    cache.put(None, "ignored", {1: 1})
    assert cache.get(None, "ignored") is None
    version = IndexVersion(("index", 1, 1), 1, 1)
    cache.put(version, "first", {1: 1})
    cache.put(version, "second", {2: 2})
    assert cache.get(version, "first") is None
    assert cache.get(version, "second") is not None
    assert cache._postings == 1
    cache.put(version, "oversized", {index: index for index in range(20)})
    assert cache.get(version, "oversized") is None
    assert cache.lengths(None, lambda: None, row_count=1, candidate_count=1) is None
    assert cache.lengths(version, lambda: None, row_count=1000, candidate_count=1) is None
    lengths = Postings.from_counts({index: 1 for index in range(2)})
    assert cache.lengths(version, lambda: lengths, row_count=2, candidate_count=2) is lengths
    assert cache.lengths(version, lambda: None, row_count=2, candidate_count=2) is lengths
    next_version = IndexVersion(("index", 1, 1), 1, 2)
    assert cache.lengths(next_version, lambda: lengths, row_count=2, candidate_count=2) is lengths
    failing_version = IndexVersion(("failed", 1, 1), 1, 1)

    def fail_load():
        raise LookupError("synthetic cache load failure")

    with pytest.raises(LookupError, match="synthetic cache load failure"):
        cache.lengths(failing_version, fail_load, row_count=2, candidate_count=2)
    assert (
        cache.lengths(failing_version, lambda: lengths, row_count=2, candidate_count=2) is lengths
    )
    cache.clear()


def test_fulltext_parser_and_connection_boundaries(tmp_path, monkeypatch):
    assert fulltext._varint(bytes([0x81, 0]), 0) == (128, 2)
    assert fulltext._varint(bytes([255] * 8 + [2]), 0)[0] > 0
    assert fulltext._unpack_integers(None).size == 0
    assert fulltext._unpack_integers("-2,0,3").tolist() == [-2, 0, 3]
    assert fulltext._unicode61_tokens("École") == ["ecole"]
    with pytest.raises(ValueError, match="malformed"):
        fulltext._unpack_integers("1,,2")
    with pytest.raises(ValueError, match="unique"):
        fulltext._unpack_counts("2,1,2,3")
    monkeypatch.setattr(fulltext, "BM25_B_ENV", "SYNTHETIC_BM25_B")
    assert fulltext.bm25_b_from_env({}) == fulltext.BM25_B_DEFAULT
    assert fulltext.bm25_b_from_env({"SYNTHETIC_BM25_B": "invalid"}) == fulltext.BM25_B_DEFAULT
    assert fulltext.bm25_b_from_env({"SYNTHETIC_BM25_B": "nan"}) == fulltext.BM25_B_DEFAULT
    assert fulltext.bm25_b_from_env({"SYNTHETIC_BM25_B": "0.4"}) == 0.4

    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(fulltext.FtsStorageError, match="Could not open"):
        fulltext.connect_database(missing, read_only=True)
    path = tmp_path / "index.sqlite3"
    database(path)
    connection = fulltext.connect_database(path, read_only=True, immutable=True)
    try:
        assert connection.index_identity is None
    finally:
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


def test_bm25_rare_postings_and_row_phrase_fallback(tmp_path, monkeypatch):
    path = tmp_path / "index.sqlite3"
    database(path)
    connection = fulltext.connect_database(path, read_only=True)
    try:
        scorer = fulltext.Bm25Scorer(connection, tokenize("2.41 numbers"), b=0.3)
        connection.execute(
            "CREATE VIRTUAL TABLE temp.fulltext_index_bm25_vocab "
            "USING fts5vocab(main, chunks_fts, instance)"
        )
        assert scorer._text_frequency(["2", "41", "2", "41"], ["2", "41"]) == 2
        expected = scorer._packed_phrase_counts

        def unavailable(_phrase):
            raise sqlite3.OperationalError("synthetic packed-query limitation")

        monkeypatch.setattr(scorer, "_packed_phrase_counts", unavailable)
        assert scorer._phrase_counts(scorer.phrases[0]) == scorer._row_phrase_counts(
            scorer.phrases[0]
        )
        monkeypatch.setattr(scorer, "_packed_phrase_counts", expected)
        assert (
            scorer.ranked(
                fts_expression(tokenize("2.41")),
                limit=3,
                document_keys=["missing"],
                excluded=set(),
                doc_weights={"first": 2.0},
            )
            == []
        )
    finally:
        connection.close()


def test_bm25_configuration_and_exact_phrase_fallbacks(tmp_path, monkeypatch):
    path = tmp_path / "index.sqlite3"
    database(path)
    with fulltext.connect_database(path) as writable:
        assert writable.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert fulltext.bm25_b_from_env({fulltext.BM25_B_ENV: "0.2"}) == 0.2
    monkeypatch.setattr(fulltext, "BM25_B_ENV", "SYNTHETIC_BM25_B")
    assert fulltext.bm25_b_from_env({"SYNTHETIC_BM25_B": "1.2"}) == 0.3
    assert fulltext.bm25_b_from_env({"SYNTHETIC_BM25_B": ""}) == 0.3
    assert fulltext.Bm25Scorer._text_frequency(["word"], []) == 0
    assert fulltext.Bm25Scorer._text_frequency(["word", "word"], ["word"]) == 2

    connection = fulltext.connect_database(path, read_only=True)
    try:
        scorer = fulltext.Bm25Scorer(connection, tokenize("2.41 numbers"), b=0.3)
        connection.execute(
            "CREATE VIRTUAL TABLE temp.fulltext_index_bm25_vocab "
            "USING fts5vocab(main, chunks_fts, instance)"
        )
        terms = scorer._row_term_counts(["2", "41"])
        assert terms["2"] and terms["41"]
        phrase = scorer._row_phrase_counts(["2", "41"])
        assert phrase
        scores = scorer._scores(np.asarray([7, 2, 1], dtype=np.int64))
        assert len(scores) == 3
        assert scorer.score(1, b"\x80", "2.41 numbers") >= 0
    finally:
        connection.close()


def test_bm25_vocab_fallbacks_keep_search_operational(tmp_path, monkeypatch):
    path = tmp_path / "index.sqlite3"
    database(path)
    connection = fulltext.connect_database(path, read_only=True)
    try:
        scorer = fulltext.Bm25Scorer(connection, tokenize("2.41"), b=0.3)
        original_term_counts = scorer._packed_term_counts

        def unavailable(_terms):
            raise sqlite3.OperationalError("synthetic packed-query limitation")

        monkeypatch.setattr(scorer, "_packed_term_counts", unavailable)
        assert scorer._lookup_vocab_frequencies({"2.41": None})
        monkeypatch.setattr(scorer, "_packed_term_counts", original_term_counts)
        monkeypatch.setattr(scorer, "_packed_phrase_counts", unavailable)
        assert scorer._phrase_counts(scorer.phrases[0])

        class MissingVocab:
            def execute(self, _query, _params=()):
                raise sqlite3.OperationalError("synthetic vocab unavailable")

        fallback = object.__new__(fulltext.Bm25Scorer)
        fallback.connection = MissingVocab()
        fallback.tokens = ["word"]
        fallback.phrases = [["word"]]
        assert fallback._lookup_vocab_frequencies({"word": None}) is None
    finally:
        connection.close()


def test_cache_length_failure_and_corrupt_size_are_safe():
    class FakeConnection:
        in_transaction = False

        def execute(self, _query):
            return self

        def fetchone(self):
            return ("1", "80")

    cache = fulltext.VOCABULARY_CACHE
    original_version = cache.version
    cache.version = lambda _connection: IndexVersion(("fake", 1, 1), 1, 1)
    try:
        scorer = object.__new__(fulltext.Bm25Scorer)
        scorer.connection = FakeConnection()
        scorer._cache_version = IndexVersion(("fake", 1, 1), 1, 1)
        scorer.row_count = 1
        assert scorer._read_lengths() is not None
        scorer.row_count = 2
        assert scorer._read_lengths() is None
    finally:
        cache.version = original_version


def test_bm25_cache_tracks_file_versions_and_releases_observers(tmp_path):
    path = tmp_path / "observed.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE marker(value INTEGER)")
    connection.commit()
    connection.close()
    raw = sqlite3.connect(path, factory=IndexConnection)
    info = Path(path).stat()
    raw.index_identity = (str(path.resolve()), info.st_dev, info.st_ino)
    cache = VocabularyCache(max_indexes=1)
    first = cache.version(raw)
    assert first is not None
    other = sqlite3.connect(path)
    other.execute("INSERT INTO marker VALUES (1)")
    other.commit()
    second = cache.version(raw)
    assert second is not None and second.data_version != first.data_version
    assert cache.version(sqlite3.connect(":memory:")) is None
    raw.index_identity = (str(path.resolve()), info.st_dev, info.st_ino + 1)
    assert cache.version(raw) is None
    cache.clear()
    raw.close()
    other.close()
