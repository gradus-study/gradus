"""BM25 cache equivalence, commit visibility, concurrency and memory bounds."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import logging
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
from threading import Barrier, Event
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.bm25_cache import (
    Postings,
    VocabularyCache,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.fulltext_index.tokenizer import (
    fts_expression,
    tokenize,
)


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch: pytest.MonkeyPatch):
    cache = VocabularyCache()
    monkeypatch.setattr(storage, "VOCABULARY_CACHE", cache)
    yield cache
    cache.clear()


def _chunk(text: str, key: str = "book.md") -> dict:
    return {
        "document_key": key,
        "source_digest": "a" * 64,
        "file_name": key,
        "locator_kind": "section",
        "content": text,
    }


def _database(path: Path, text: str = "alpha alpha beta 2.41 x-2 café 共形映射") -> Path:
    connection = storage.create_database(path)
    with connection:
        storage.replace_document(connection, document_key="book.md", chunks=[_chunk(text)])
        storage.replace_document(
            connection, document_key="other.md", chunks=[_chunk("beta filler", "other.md")]
        )
    connection.close()
    return path


def _legacy_frequencies(self):
    """Frozen pre-cache vocabulary queries, including phrase and fallback checks."""
    try:
        self.connection.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS {self.VOCAB_TABLE} "
            "USING fts5vocab(main, chunks_fts, instance)"
        )
    except sqlite3.Error:
        return None
    frequencies = []
    for token, phrase in zip(self.tokens, self.phrases, strict=True):
        if len(phrase) == 1:
            counts = {
                int(doc): int(count)
                for doc, count in self.connection.execute(
                    f"SELECT doc, count(*) FROM {self.VOCAB_TABLE} WHERE term=? GROUP BY doc",
                    (phrase[0],),
                )
            }
        else:
            counts = self._phrase_counts(phrase)
        if len(counts) != self._match_count(token):
            return None
        frequencies.append(counts)
    return frequencies


def _scored(path: Path, query: str, b: float) -> tuple[bytes, list[str]]:
    statements = []
    connection = storage.connect_database(path, read_only=True)
    try:
        connection.set_trace_callback(statements.append)
        scorer = storage.Bm25Scorer(connection, tokenize(query), b=b)
        ranked = scorer.ranked(
            fts_expression(tokenize(query), any_term=True),
            limit=100,
            document_keys=None,
            excluded=set(),
            doc_weights={"book.md": 0.75},
        )
        return b"".join(struct.pack("!Qd", rowid, score) for rowid, score in ranked), statements
    finally:
        connection.close()


def _vocab_selects(statements: list[str]) -> list[str]:
    return [sql for sql in statements if sql.startswith("SELECT") and "bm25_vocab" in sql]


@pytest.mark.parametrize("b", [0.0, 0.3, 0.75, 1.0])
@pytest.mark.parametrize("query", ["alpha beta missing", "2.41 x-2", "café 共形映射"])
def test_cold_and_warm_scores_and_search_bytes_equal_legacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str, b: float
) -> None:
    path = _database(tmp_path / "index.db")
    with monkeypatch.context() as legacy:
        legacy.setattr(storage.Bm25Scorer, "_vocab_frequencies", _legacy_frequencies)
        expected, _ = _scored(path, query, b)
        expected_search = json.dumps(
            storage.search_database(path, query, top_k=10, bm25_b=b), ensure_ascii=False
        ).encode()
    cold, cold_sql = _scored(path, query, b)
    warm, warm_sql = _scored(path, query, b)
    assert cold == warm == expected
    assert _vocab_selects(cold_sql)
    assert not _vocab_selects(warm_sql)
    assert not any("MATCH" in sql and "count(*)" in sql for sql in warm_sql)
    assert (
        json.dumps(
            storage.search_database(path, query, top_k=10, bm25_b=b), ensure_ascii=False
        ).encode()
        == expected_search
    )


def test_missing_single_terms_are_batched_and_negative_hits_cached(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    _, cold = _scored(path, "alpha beta absent", 0.3)
    assert len(_vocab_selects(cold)) == 1
    assert "UNION ALL" in _vocab_selects(cold)[0]
    _, partial = _scored(path, "alpha absent filler", 0.3)
    assert len(_vocab_selects(partial)) == 1
    assert "WHERE term='filler'" in _vocab_selects(partial)[0]
    _, warm = _scored(path, "absent", 0.3)
    assert not _vocab_selects(warm)


def test_search_logs_vocab_timing_and_cache_counts_without_query_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = _database(tmp_path / "private-library.db")
    ticks = iter([1.0, 1.0025, 2.0, 2.0025, 3.0, 3.0025])
    monkeypatch.setattr(storage, "perf_counter", lambda: next(ticks))
    stat = path.stat()
    with caplog.at_level(logging.INFO, logger=storage.logger.name):
        for query in ("alpha beta absent", "alpha absent filler", "absent"):
            storage.search_database(path, query, top_k=10)

    records = [record for record in caplog.records if record.name == storage.logger.name]
    assert len(records) == 3
    # One packed row per missed term.
    for record, (terms, hits, misses) in zip(
        records, [(3, 0, 3), (3, 2, 1), (1, 1, 0)], strict=True
    ):
        assert record.levelno == logging.INFO
        assert record.duration_ms == pytest.approx(2.5)
        assert (record.term_count, record.cache_hits, record.cache_misses) == (terms, hits, misses)
        assert record.rows_read == misses
        assert record.index_id == f"{stat.st_dev}:{stat.st_ino}"
        assert record.getMessage() == (
            f"fulltext_index_bm25_vocab_lookup duration_ms=2.500 term_count={terms} "
            f"cache_hits={hits} cache_misses={misses} rows_read={misses} "
            f"index_id={stat.st_dev}:{stat.st_ino}"
        )
        serialized = json.dumps(record.__dict__, default=str)
        for private_text in ("alpha", "beta", "absent", "filler", str(path), "book.md"):
            assert private_text not in serialized


def test_vocab_timing_is_logged_on_row_text_fallback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = _database(tmp_path / "index.db", "ậ alpha")
    with caplog.at_level(logging.INFO, logger=storage.logger.name):
        storage.search_database(path, "ậ", top_k=10)

    records = [record for record in caplog.records if record.name == storage.logger.name]
    assert len(records) == 1
    assert records[0].duration_ms >= 0
    assert (records[0].term_count, records[0].cache_hits, records[0].cache_misses) == (1, 0, 1)
    assert "ậ" not in records[0].getMessage()


@pytest.mark.parametrize("mutation", ["replace", "delete", "external"])
def test_committed_writes_invalidate_even_with_writer_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    path = _database(tmp_path / "index.db")
    before, _ = _scored(path, "alpha beta", 0.3)
    writer = storage.connect_database(path)
    try:
        if mutation == "external":
            subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "import sqlite3, sys; c=sqlite3.connect(sys.argv[1]); "
                    "c.execute(\"UPDATE chunks_fts SET search_text='beta beta'\"); c.commit()",
                    str(path),
                ],
                check=True,
            )
        else:
            with writer:
                if mutation == "delete":
                    storage.delete_document(writer, "book.md")
                else:
                    storage.replace_document(
                        writer, document_key="book.md", chunks=[_chunk("beta beta")]
                    )
        after, statements = _scored(path, "alpha beta", 0.3)
        assert _vocab_selects(statements)
        assert after != before
        with monkeypatch.context() as legacy:
            legacy.setattr(storage.Bm25Scorer, "_vocab_frequencies", _legacy_frequencies)
            assert after == _scored(path, "alpha beta", 0.3)[0]
        assert after == _scored(path, "alpha beta", 0.3)[0]
    finally:
        writer.close()


def test_private_writes_and_old_snapshots_never_poison_shared_cache(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    expected, _ = _scored(path, "alpha", 0.3)
    writer = storage.connect_database(path)
    reader = storage.connect_database(path, read_only=True)
    try:
        reader.execute("BEGIN")
        old = storage.Bm25Scorer(reader, ["alpha"], b=0.3).frequencies
        storage.replace_document(writer, document_key="book.md", chunks=[_chunk("beta beta")])
        private = storage.Bm25Scorer(writer, ["alpha"], b=0.3)
        assert private.frequencies == [{}]
        assert writer.in_transaction
        assert _scored(path, "alpha", 0.3)[0] == expected
        writer.rollback()
        assert _scored(path, "alpha", 0.3)[0] == expected
        with writer:
            storage.replace_document(writer, document_key="book.md", chunks=[_chunk("beta")])
        assert storage.Bm25Scorer(reader, ["alpha"], b=0.3).frequencies == old
        assert reader.in_transaction
        assert _scored(path, "alpha", 0.3)[0] != expected
    finally:
        reader.close()
        writer.close()


def test_concurrent_misses_and_cache_values_are_isolated(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    barrier = Barrier(6)

    def score(_: int) -> bytes:
        barrier.wait(timeout=10)
        return _scored(path, "alpha beta 2.41", 0.3)[0]

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(score, range(6)))
    assert all(result == results[0] for result in results)
    assert not _vocab_selects(_scored(path, "alpha beta 2.41", 0.3)[1])
    connection = storage.connect_database(path, read_only=True)
    try:
        scorer = storage.Bm25Scorer(connection, ["alpha"], b=0.3)
        with pytest.raises(TypeError):
            scorer.frequencies[0][1] = 999
    finally:
        connection.close()


@pytest.mark.parametrize("stage", ["snapshot", "frequencies"])
def test_commit_during_scorer_construction_does_not_publish_old_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    path = _database(tmp_path / "index.db")
    expected, _ = _scored(path, "alpha", 0.3)
    storage.VOCABULARY_CACHE.clear()
    method = "_averages" if stage == "snapshot" else "_match_count"
    original = getattr(storage.Bm25Scorer, method)

    def write_after_read(self, *args):
        result = original(self, *args)
        writer = storage.connect_database(path)
        try:
            with writer:
                storage.replace_document(writer, document_key="book.md", chunks=[_chunk("beta")])
        finally:
            writer.close()
        return result

    with monkeypatch.context() as racing:
        racing.setattr(storage.Bm25Scorer, method, write_after_read)
        reader = storage.connect_database(path, read_only=True)
        try:
            scorer = storage.Bm25Scorer(reader, ["alpha"], b=0.3)
            assert scorer.frequencies == [{1: 1}]
        finally:
            reader.close()
    after, sql = _scored(path, "alpha", 0.3)
    assert after != expected
    assert _vocab_selects(sql)


def test_unicode_disagreement_keeps_row_text_fallback(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db", "ậ alpha")
    reader = storage.connect_database(path, read_only=True)
    try:
        assert storage.Bm25Scorer(reader, ["ậ"], b=0.3).frequencies is None
        assert storage.Bm25Scorer(reader, ["ậ"], b=0.3).frequencies is None
    finally:
        reader.close()


def test_index_identity_rebuild_and_observer_eviction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = VocabularyCache(max_indexes=1)
    monkeypatch.setattr(storage, "VOCABULARY_CACHE", cache)
    try:
        path = _database(tmp_path / "index.db")
        original, _ = _scored(path, "alpha", 0.3)
        other = _database(tmp_path / "other.db", "beta")
        assert _scored(other, "alpha", 0.3)[0] != original
        assert _vocab_selects(_scored(path, "alpha", 0.3)[1])
        old_connection = storage.connect_database(path, read_only=True)
        try:
            # Move all WAL files together, as a retained observer keeps them open.
            for suffix in ("", "-wal", "-shm"):
                source = Path(str(path) + suffix)
                if source.exists():
                    source.rename(tmp_path / ("retired.db" + suffix))
            _database(path, "beta")
            assert cache.version(old_connection) is None
            after, statements = _scored(path, "alpha", 0.3)
            assert after != original
            assert _vocab_selects(statements)
        finally:
            old_connection.close()
    finally:
        cache.clear()


def test_lru_bounds_terms_postings_and_observers(tmp_path: Path) -> None:
    cache = VocabularyCache(max_indexes=1, max_terms=2, max_postings=3)
    path = _database(tmp_path / "index.db")
    connection = storage.connect_database(path, read_only=True)
    try:
        version = cache.version(connection)
        counts = {1: 1, 2: 2}
        cache.put(version, "alpha", counts)
        counts[1] = 999
        assert cache.get(version, "alpha") == {1: 1, 2: 2}
        cache.put(version, "beta", {1: 1, 2: 1})
        assert cache.get(version, "alpha") is None
        cache.put(version, "oversize", dict.fromkeys(range(4), 1))
        assert cache.get(version, "oversize") is None
        cache.put(version, "empty1", {})
        cache.put(version, "empty2", {})
        assert cache.get(version, "beta") is None
        assert len(cache._entries) == 2
        assert cache._postings == 0
    finally:
        connection.close()
        cache.clear()


def test_pipeline_reingestion_single_file_deletion_and_rebuild(tmp_path: Path) -> None:
    text = "alpha alpha"

    def loader(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(
                text=text,
                metadata={
                    "document_key": path.name,
                    "file_name": path.name,
                    "source_digest": "a" * 64,
                    "page_index": 0,
                    "page": 1,
                    "page_status": "searchable",
                },
            )
        ]

    pipeline = FulltextIndex(str(tmp_path / "kbs"), document_loader=loader)
    source = str(tmp_path / "book.md")
    Path(source).write_text("synthetic", encoding="utf-8")
    assert pipeline._initialize_sync("books", [source])
    path = pipeline._fulltext_index_version(tmp_path / "kbs/books") / storage.DB_FILENAME
    assert storage.search_database(path, "alpha", top_k=5)
    text = "beta beta"
    assert pipeline._add_sync("books", [source])
    assert not storage.search_database(path, "alpha", top_k=5)
    assert storage.search_database(path, "beta", top_k=5)
    assert pipeline._remove_document_sync("books", "book.md")
    assert not storage.search_database(path, "beta", top_k=5)
    assert pipeline._initialize_sync("books", [source])
    rebuilt = pipeline._fulltext_index_version(tmp_path / "kbs/books") / storage.DB_FILENAME
    assert storage.search_database(rebuilt, "beta", top_k=5)


def test_byte_budget_evicts_lru_and_keeps_arrays_read_only(tmp_path: Path) -> None:
    cache = VocabularyCache(max_bytes=48)
    reader = storage.connect_database(_database(tmp_path / "index.db"), read_only=True)
    try:
        version = cache.version(reader)
        assert version is not None
        cache.put(version, "two", {5: 1, 2: 2})
        cache.put(version, "one", {3: 1})
        postings = cache.get(version, "two")
        assert postings is not None
        assert postings.docs.tolist() == [2, 5]
        assert postings.counts.tolist() == [2, 1]
        assert cache._bytes == 48
        for column in (postings.docs, postings.counts):
            with pytest.raises(ValueError):
                column[0] = 0
        cache.put(version, "new", {7: 1})
        assert cache.get(version, "one") is None
        assert cache.get(version, "two") is postings
        cache.put(version, "large", dict.fromkeys(range(4), 1))
        assert cache.get(version, "large") is None
        assert cache._bytes == 48
    finally:
        reader.close()
        cache.clear()


def test_validation_batched_and_lengths_reused_until_commit(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    _, cold = _scored(path, "alpha beta absent 2.41", 0.3)
    checks = [sql for sql in cold if "count(*)" in sql and "MATCH" in sql]
    assert len(checks) == 1 and checks[0].count("UNION ALL") == 3
    _, warm = _scored(path, "beta filler", 0.75)
    assert not any("chunks_fts_docsize" in sql for sql in warm)
    writer = storage.connect_database(path)
    try:
        with writer:
            storage.replace_document(writer, document_key="book.md", chunks=[_chunk("alpha")])
    finally:
        writer.close()
    _, changed = _scored(path, "alpha", 0.3)
    for statements in (cold, changed):
        assert sum("SELECT id, sz FROM chunks_fts_docsize" in sql for sql in statements) == 1


def test_four_thread_search_matches_single_thread(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    queries = ["alpha beta", "2.41 filler", "absent", "beta café"] * 3
    barrier = Barrier(4)

    def search(query: str):
        return storage.search_database(path, query, top_k=100, doc_weights={"book.md": 1.5})

    def concurrent(query: str):
        barrier.wait(timeout=10)
        return search(query)

    assert search("") == []
    expected = list(map(search, queries))
    storage.VOCABULARY_CACHE.clear()
    with ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(concurrent, queries)) == expected


def test_cached_token_survives_uncached_unicode_match_count_disagreement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _database(tmp_path / "index.db", "ậ alpha alpha beta")
    with monkeypatch.context() as legacy:
        legacy.setattr(storage.Bm25Scorer, "_vocab_frequencies", _legacy_frequencies)
        expected, _ = _scored(path, "alpha ậ beta", 0.3)
    _scored(path, "alpha", 0.3)
    actual, statements = _scored(path, "alpha ậ beta", 0.3)
    assert actual == expected
    assert "m.search_text" in next(sql for sql in statements if "LEFT JOIN" in sql)
    reader = storage.connect_database(path, read_only=True)
    try:
        scorer = storage.Bm25Scorer(reader, ["alpha", "ậ", "beta"], b=0.3)
        assert scorer.frequencies is None
        assert scorer._hits == {"alpha": 1, "ậ": 1, "beta": 2}
    finally:
        reader.close()


@pytest.mark.parametrize("reason", ["transaction", "unknown_identity", "observer_failure"])
def test_uncacheable_versions_read_only_candidate_docsizes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    path = _database(tmp_path / "index.db")
    expected, _ = _scored(path, "alpha beta", 0.3)
    storage.VOCABULARY_CACHE.clear()
    reader = storage.connect_database(path, read_only=True)
    statements = []
    try:
        if reason == "transaction":
            reader.execute("BEGIN")
        elif reason == "unknown_identity":
            reader.index_identity = None
        else:
            monkeypatch.setattr(storage.VOCABULARY_CACHE, "version", lambda _: None)
        reader.set_trace_callback(statements.append)
        for _ in range(2):
            scorer = storage.Bm25Scorer(reader, ["alpha", "beta"], b=0.3)
            assert scorer._cache_version is None
            ranked = scorer.ranked(
                fts_expression(["alpha", "beta"], any_term=True),
                limit=100,
                document_keys=None,
                excluded=set(),
                doc_weights={"book.md": 0.75},
            )
            assert b"".join(struct.pack("!Qd", *row) for row in ranked) == expected
        assert not any("SELECT id, sz FROM chunks_fts_docsize" in sql for sql in statements)
        assert sum("LEFT JOIN chunks_fts_docsize AS d" in sql for sql in statements) == 2
        assert not storage.VOCABULARY_CACHE._lengths
    finally:
        reader.close()


def test_lengths_over_budget_use_candidate_path_without_allocating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _database(tmp_path / "index.db")
    expected, _ = _scored(path, "alpha beta", 0.3)
    cache = VocabularyCache(max_bytes=16)  # Two rows require 32 bytes of lengths.
    monkeypatch.setattr(storage, "VOCABULARY_CACHE", cache)
    monkeypatch.setattr(
        storage.Bm25Scorer,
        "_read_lengths",
        lambda _: pytest.fail("oversized lengths must not be allocated"),
    )
    try:
        for _ in range(2):
            actual, statements = _scored(path, "alpha beta", 0.3)
            assert actual == expected
            assert any("LEFT JOIN chunks_fts_docsize AS d" in sql for sql in statements)
        assert not cache._lengths
        assert cache._bytes <= cache.max_bytes
    finally:
        cache.clear()


def test_sparse_candidates_defer_lengths_until_a_broad_query(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    writer = storage.connect_database(path)
    try:
        with writer:
            for index in range(20):
                key = f"filler-{index}"
                storage.replace_document(writer, document_key=key, chunks=[_chunk("filler", key)])
    finally:
        writer.close()
    expected, sparse = _scored(path, "alpha", 0.3)
    assert not any("SELECT id, sz FROM chunks_fts_docsize" in sql for sql in sparse)
    assert any("LEFT JOIN chunks_fts_docsize AS d" in sql for sql in sparse)
    assert not storage.VOCABULARY_CACHE._lengths
    _, broad = _scored(path, "filler", 0.3)
    assert sum("SELECT id, sz FROM chunks_fts_docsize" in sql for sql in broad) == 1
    actual, warm = _scored(path, "alpha", 0.3)
    assert actual == expected
    assert not any("chunks_fts_docsize" in sql for sql in warm)
    lengths = next(iter(storage.VOCABULARY_CACHE._lengths.values()))
    for column in (lengths.docs, lengths.counts):
        with pytest.raises(ValueError):
            column.setflags(write=True)


def test_large_selective_or_uses_shared_lengths_and_never_scalar_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _database(tmp_path / "index.db")
    writer = storage.connect_database(path)
    try:
        with writer:
            writer.executemany(
                "INSERT INTO chunks_fts(document_key, search_text) VALUES ('filler', ?)",
                [("alpha" if index < 300 else "filler",) for index in range(3000)],
            )
    finally:
        writer.close()
    monkeypatch.setattr(
        storage.Bm25Scorer, "score", lambda *_: pytest.fail("large OR used scalar scoring")
    )
    expected, cold = _scored(path, "alpha absent", 0.3)
    assert any("group_concat(hex(sz))" in sql for sql in cold)
    assert not any("LEFT JOIN chunks_fts_docsize" in sql for sql in cold)
    cached = next(iter(storage.VOCABULARY_CACHE._lengths.values()))
    barrier = Barrier(4)

    def score(_: int) -> bytes:
        barrier.wait(timeout=10)
        actual, warm = _scored(path, "alpha absent", 0.3)
        assert not any("chunks_fts_docsize" in sql for sql in warm)
        assert next(iter(storage.VOCABULARY_CACHE._lengths.values())) is cached
        return actual

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert list(executor.map(score, range(4))) == [expected] * 4


def test_concurrent_lengths_load_once_without_holding_cache_lock(tmp_path: Path) -> None:
    cache = storage.VOCABULARY_CACHE
    reader = storage.connect_database(_database(tmp_path / "index.db"), read_only=True)
    version = cache.version(reader)
    reader.close()
    assert version is not None
    started, release = Event(), Event()
    loads = []
    value = Postings.from_counts({1: 3, 2: 4})

    def load() -> Postings:
        loads.append(True)
        started.set()
        assert release.wait(timeout=10)
        return value

    def lengths() -> Postings | None:
        return cache.lengths(version, load, row_count=2, candidate_count=2)

    with ThreadPoolExecutor(max_workers=3) as executor:
        first = executor.submit(lengths)
        assert started.wait(timeout=10)
        second = executor.submit(lengths)
        # A blocked scan must leave other cache operations available to another thread.
        probe = executor.submit(cache.get, version, "absent")
        try:
            assert probe.result(timeout=5) is None
        finally:
            release.set()
        assert first.result(timeout=10) is second.result(timeout=10) is value
    assert loads == [True]


def test_packed_match_counts_map_explicit_indices_when_rows_are_reordered(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    reader = storage.connect_database(path, read_only=True)

    class ReorderedCountsConnection:
        def __getattr__(self, name):
            return getattr(reader, name)

        def execute(self, sql, params=()):
            cursor = reader.execute(sql, params)
            if "group_concat(i || ':' || n)" in sql:
                packed = cursor.fetchone()[0]
                return SimpleNamespace(fetchone=lambda: (",".join(reversed(packed.split(","))),))
            return cursor

    try:
        scorer = storage.Bm25Scorer(ReorderedCountsConnection(), ["alpha", "beta", "absent"], b=0.3)
        assert scorer._hits == {"alpha": 1, "beta": 2, "absent": 0}
        assert scorer.frequencies is not None
    finally:
        reader.close()
