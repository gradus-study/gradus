"""Packed BM25 vocabulary reads equal the row-wise reads, under threads too."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import struct
from threading import Barrier
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.bm25_cache import (
    VocabularyCache,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index.tokenizer import (
    fts_expression,
    tokenize,
)

QUERIES = [
    "alpha beta gamma",  # plain terms
    "2.41 x-y f(x)",  # unicode61 splits these into multi-token phrases
    "2 2.41 2.5",  # a term that occurs several times in one row (tf > 1)
    "共形映射 解析函数",  # CJK bigrams
    "café 共形映射 x-y",  # mixed
    "absent 不存在",  # no match
]


@pytest.fixture(autouse=True)
def no_cache(monkeypatch: pytest.MonkeyPatch):
    """Every lookup misses, so each one reads the vocabulary."""
    cache = VocabularyCache()
    monkeypatch.setattr(cache, "get", lambda version, token: None)
    monkeypatch.setattr(storage, "VOCABULARY_CACHE", cache)
    yield cache
    cache.clear()


def _chunk(text: str, key: str) -> dict:
    return {
        "document_key": key,
        "source_digest": "a" * 64,
        "file_name": key,
        "locator_kind": "section",
        "content": text,
    }


def _database(path: Path, copies: int = 1) -> Path:
    texts = [
        "alpha beta 2.41 2.5 2 x-y f(x) café 共形映射",
        "beta gamma 解析函数 共形映射 x-y 2.41",
        "alpha alpha gamma 2 f(x) 解析",
        "delta filler",
    ]
    connection = storage.create_database(path)
    with connection:
        for copy in range(copies):
            for index, text in enumerate(texts):
                key = f"book-{copy}-{index % 2}.md"
                storage.replace_document(
                    connection, document_key=f"{key}#{index}", chunks=[_chunk(text, key)]
                )
    connection.close()
    return path


def _reference_frequencies(connection: sqlite3.Connection, tokens: list[str]):
    """Reference: row-wise reads (one row per posting or instance)."""
    table = storage.Bm25Scorer.VOCAB_TABLE
    connection.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5vocab(main, chunks_fts, instance)"
    )
    result = []
    for token in tokens:
        phrase = storage._unicode61_tokens(token)
        if len(phrase) == 1:
            counts = {
                int(doc): int(n)
                for doc, n in connection.execute(
                    f"SELECT doc, count(*) FROM {table} WHERE term=? GROUP BY doc", (phrase[0],)
                )
            }
        else:
            positions = []
            for term in phrase:
                found: dict = {}
                for doc, column, offset in connection.execute(
                    f"SELECT doc, col, offset FROM {table} WHERE term=?", (term,)
                ):
                    found.setdefault((int(doc), str(column)), set()).add(int(offset))
                positions.append(found)
            counts = {}
            for (doc, column), starts in positions[0].items():
                hits = sum(
                    1
                    for start in starts
                    if all(
                        start + i in positions[i].get((doc, column), ())
                        for i in range(1, len(phrase))
                    )
                )
                if hits:
                    counts[doc] = counts.get(doc, 0) + hits
        result.append(counts)
    return result


def _lookup(path: Path, query: str, *, limit: int | None = None, trace: list | None = None):
    connection = storage.connect_database(path, read_only=True)
    try:
        if trace is not None:
            connection.set_trace_callback(trace.append)
        if limit is not None:
            connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, limit)
        tokens = tokenize(query)
        scorer = storage.Bm25Scorer(connection, tokens, b=0.3)
        ranked = scorer.ranked(
            fts_expression(tokens, any_term=True),
            limit=100,
            document_keys=None,
            excluded=set(),
            doc_weights={"book-0-0.md": 0.5},
        )
        packed = b"".join(struct.pack("!Qd", rowid, score) for rowid, score in ranked)
        frequencies = None if scorer.frequencies is None else [dict(f) for f in scorer.frequencies]
        return frequencies, packed, scorer.rows_read
    finally:
        connection.close()


@pytest.mark.parametrize("query", QUERIES)
def test_packed_frequencies_equal_row_wise_reference(tmp_path: Path, query: str) -> None:
    path = _database(tmp_path / "index.db")
    frequencies, _, rows_read = _lookup(path, query)
    connection = storage.connect_database(path, read_only=True)
    try:
        assert frequencies == _reference_frequencies(connection, tokenize(query))
    finally:
        connection.close()
    # One packed row per distinct term or phrase, never one per posting.
    assert rows_read <= len(tokenize(query))


def test_tf_above_one_and_phrases_are_counted(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db")
    frequencies, _, _ = _lookup(path, "2 2.41 x-y")
    assert frequencies is not None
    assert frequencies[0][1] == 3  # "2", "2.41" and "2.5" each contribute a "2"
    assert frequencies[1] == {1: 1, 2: 1}
    assert frequencies[2] == {1: 1, 2: 1}


@pytest.mark.parametrize("query", QUERIES)
def test_row_wise_fallback_gives_identical_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    path = _database(tmp_path / "index.db")
    packed = _lookup(path, query)

    def broken(*_args, **_kwargs):
        raise ValueError("malformed packed value")

    with monkeypatch.context() as patch:
        patch.setattr(storage, "_unpack_counts", broken)
        patch.setattr(storage.Bm25Scorer, "_packed_match_rows", broken)
        fallback = _lookup(path, query)
    assert fallback[:2] == packed[:2]


@pytest.mark.parametrize("query", QUERIES)
def test_sqlite_length_limit_falls_back_to_row_wise(tmp_path: Path, query: str) -> None:
    path = _database(tmp_path / "index.db", copies=400)
    expected = _lookup(path, query)
    connection = sqlite3.connect(path)
    try:
        # Stored blobs must stay readable; only the packed values exceed the limit.
        stored = connection.execute(
            "SELECT max((SELECT max(length(block)) FROM chunks_fts_data),"
            " (SELECT max(length(search_text)) FROM chunks_fts),"
            " (SELECT max(length(sz)) FROM chunks_fts_docsize))"
        ).fetchone()[0]
    finally:
        connection.close()
    # A packed value longer than SQLITE_LIMIT_LENGTH raises "string or blob too big".
    limited = _lookup(path, query, limit=int(stored) + 1)
    assert limited[:2] == expected[:2]
    if query == "alpha beta gamma":
        assert limited[2] > expected[2]  # the row-wise path really ran


def test_concurrent_lookups_equal_single_thread_and_stay_packed(tmp_path: Path) -> None:
    path = _database(tmp_path / "index.db", copies=50)
    queries = QUERIES * 4
    single = [_lookup(path, query) for query in queries]
    barrier = Barrier(4)

    def run(query: str):
        barrier.wait(timeout=10)
        statements: list[str] = []
        result = _lookup(path, query, trace=statements)
        reads = [
            sql
            for sql in statements
            if sql.lstrip().startswith("SELECT")
            and ("bm25_vocab" in sql or "MATCH" in sql)
            and not sql.startswith("SELECT count(*) FROM chunks_fts WHERE chunks_fts MATCH")
        ]
        # Vocabulary and candidate reads stay packed (the MATCH count check is one row).
        assert reads and all("group_concat" in sql for sql in reads), reads
        return result

    with ThreadPoolExecutor(max_workers=4) as executor:
        for start in range(0, len(queries), 4):
            batch = list(executor.map(run, queries[start : start + 4]))
            assert [result[:2] for result in batch] == [
                result[:2] for result in single[start : start + 4]
            ]
            for query, (_, _, rows_read) in zip(queries[start : start + 4], batch, strict=True):
                # Row-wise reads would step one row per posting (hundreds here).
                assert rows_read <= len(tokenize(query))


@pytest.mark.parametrize("query", [*QUERIES, "alpha beta", "alpha missing", "ậ alpha"])
@pytest.mark.parametrize("weighted", [False, True])
def test_numpy_ranking_matches_scalar_reference_with_and_or_and_weights(
    tmp_path: Path, query: str, weighted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _database(tmp_path / "index.db", copies=8)
    connection = storage.connect_database(path)
    try:
        with connection:
            storage.delete_document(connection, "book-0-1.md")
            storage.replace_document(
                connection, document_key="edge", chunks=[_chunk("ậ alpha", "edge")]
            )
        tokens = tokenize(query)
        scorer = storage.Bm25Scorer(connection, tokens, b=0.3)
        assert (scorer.frequencies is None) == ("ậ" in query)
        weights = {f"book-{copy}-0.md": 0.5 for copy in range(8)} if weighted else {}
        scalar = scorer.score
        for expression in (fts_expression(tokens), fts_expression(tokens, any_term=True)):
            rows = connection.execute(
                "SELECT chunks_fts.rowid, document_key, search_text, sz FROM chunks_fts "
                "JOIN chunks_fts_docsize ON id=chunks_fts.rowid WHERE chunks_fts MATCH ?",
                (expression,),
            )
            expected = [
                (rowid, scalar(rowid, size, text) * weights.get(key, 1.0))
                for rowid, key, text, size in rows
            ]
            expected.sort(key=lambda item: (-item[1], item[0]))
            if scorer.frequencies is not None:
                # Sparse cold queries may use the candidate-only scalar path.
                use_arrays = scorer.lengths is not None or len(expected) * 8 >= scorer.row_count
                monkeypatch.setattr(
                    scorer,
                    "score",
                    (lambda *_: pytest.fail("unexpected scalar fallback"))
                    if use_arrays
                    else scalar,
                )
            actual = scorer.ranked(
                expression,
                limit=11,
                document_keys=None,
                excluded=set(),
                doc_weights=weights,
            )
            assert [rowid for rowid, _ in actual] == [rowid for rowid, _ in expected[:11]]
            assert [score for _, score in actual] == pytest.approx(
                [score for _, score in expected[:11]], abs=2e-14
            )
    finally:
        connection.close()


@pytest.mark.parametrize(
    "packed",
    ["1,2junk", "1,2,3,4junk", "1,2,", "1,,2", "1,2,3", ",", "1,2,3,", "1, 2", "1,２"],
)
def test_malformed_postings_raise_value_error(packed: str) -> None:
    with pytest.raises(ValueError):
        storage._unpack_counts(packed)


@pytest.mark.parametrize("stage", ["term", "phrase", "candidate"])
def test_malformed_packs_fall_back_with_identical_ranking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    path = _database(tmp_path / "index.db")
    query = "alpha beta" if stage != "phrase" else "2.41 x-y"
    expected = _lookup(path, query)
    connect = storage.connect_database
    corrupted = []

    class MalformedConnection:
        def __init__(self, connection):
            self.connection = connection

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, sql, params=()):
            cursor = self.connection.execute(sql, params)
            if stage == "candidate" and "group_concat(rowid)" in sql:
                row = list(cursor.fetchone())
                row[1] += "junk"
                corrupted.append(sql)
                return SimpleNamespace(fetchone=lambda: row)
            if "group_concat(doc || ',' || n)" in sql:
                rows = cursor.fetchall()
                if stage == "term" and "SELECT ?," in sql:
                    rows = [(term, packed + "junk" if packed else packed) for term, packed in rows]
                    corrupted.append(sql)
                    return SimpleNamespace(fetchall=lambda: rows)
                if stage == "phrase" and "WITH p0" in sql:
                    packed = rows[0][0]
                    corrupted.append(sql)
                    return SimpleNamespace(fetchone=lambda: (packed + "junk",))
                return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0])
            return cursor

    monkeypatch.setattr(
        storage,
        "connect_database",
        lambda *args, **kwargs: MalformedConnection(connect(*args, **kwargs)),
    )
    actual = _lookup(path, query)
    assert corrupted
    assert actual[:2] == expected[:2]
