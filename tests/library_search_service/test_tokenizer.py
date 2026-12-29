"""Tokenizer term-frequency preservation and FTS5 query deduplication tests."""

from __future__ import annotations

from library_search_service.storage.library import LibraryRegistry, add_document
from library_search_service.storage.tokenizer import (
    ENGLISH_STOPWORDS,
    filter_query_tokens,
    fts_expression,
    query_tokens,
    tokenize,
)


def _passage(chunk_id: str, text: str) -> dict[str, object]:
    return {
        "chunk_id": chunk_id,
        "text": text,
        "search_view": text,
        "source_digest": "digest",
        "file_name": "sample.pdf",
        "page_index": 0,
        "page": 1,
        "page_label": "1",
        "section": "Section 1",
        "locator_kind": "page",
        "block_ids": ["b1"],
        "page_source": None,
        "alignment_score": None,
        "alignment_method": None,
        "reference_text": "",
    }


def test_tokenize_preserves_repeated_ascii_and_cjk_tokens():
    assert tokenize("signal signal noise") == ["signal", "signal", "noise"]
    assert tokenize("Signals signal noise") == ["signal", "signal", "noise"]
    assert tokenize("矩阵和矩阵") == ["矩阵", "阵和", "和矩", "矩阵"]


def test_fts_expression_deduplicates_query_tokens():
    assert fts_expression(["signal", "signal", "noise"]) == '"signal" AND "noise"'
    assert fts_expression(["signal", "signal", "noise"], any_term=True) == '"signal" OR "noise"'
    assert fts_expression([]) == ""


def test_filter_query_tokens_strips_english_stopwords_with_fallback():
    assert "the" in ENGLISH_STOPWORDS
    assert "of" in ENGLISH_STOPWORDS
    assert filter_query_tokens(["what", "is", "the", "derivative", "of", "the", "curve"]) == [
        "derivative",
        "curve",
    ]
    assert filter_query_tokens(["what", "is", "the", "of"]) == ["what", "is", "the", "of"]
    assert filter_query_tokens(["矩阵", "is", "matrix", "matrix"]) == ["矩阵", "matrix"]
    assert filter_query_tokens([]) == []


def test_query_tokens_preserves_academic_identifiers():
    assert query_tokens("vitamin A") == ["vitamin", "a"]
    assert query_tokens("matrix I") == ["matrix", "i"]
    assert query_tokens("NOT gate") == ["not", "gate"]
    assert query_tokens("what is a NOT gate") == ["not", "gate"]
    assert query_tokens("维生素 A") == ["维生", "生素", "a"]
    assert query_tokens("矩阵 I") == ["矩阵", "i"]
    assert query_tokens("NOT 门") == ["not", "门"]
    assert query_tokens("WHAT IS THE DERIVATIVE") == ["derivative"]
    assert query_tokens("what is the") == ["what", "is", "the"]
    assert query_tokens("vitamin A", strip_stopwords=True) == ["vitamin", "a"]
    assert query_tokens("what is vitamin A", strip_stopwords=False) == [
        "what",
        "is",
        "vitamin",
        "a",
    ]


def test_add_document_preserves_tf_for_bm25_ranking(tmp_path):
    registry = LibraryRegistry(tmp_path)
    once = "signal noise alpha beta gamma"
    repeated = "signal signal signal noise alpha"
    add_document(
        registry,
        "tf-lab",
        "doc-1",
        False,
        [_passage("c-once", once), _passage("c-repeated", repeated)],
        [],
    )
    store = registry.open("tf-lab", create=False, read_only=True)
    try:
        stored = {
            row[0]: row[1]
            for row in store.connection.execute(
                """SELECT c.chunk_id, f.search_text
                   FROM library_passages AS c
                   JOIN chunks_fts AS f ON f.rowid=c.internal_chunk_id
                   ORDER BY c.internal_chunk_id"""
            )
        }
        assert stored["c-once"] == "signal noise alpha beta gamma"
        assert stored["c-repeated"] == "signal signal signal noise alpha"

        ranked = [
            (row[0], float(row[1]))
            for row in store.connection.execute(
                """SELECT p.chunk_id, bm25(chunks_fts)
                   FROM chunks_fts
                   JOIN library_passages AS p ON p.internal_chunk_id=chunks_fts.rowid
                   WHERE chunks_fts MATCH '"signal"'
                   ORDER BY 2"""
            )
        ]
        assert [chunk_id for chunk_id, _score in ranked] == ["c-repeated", "c-once"]
        assert ranked[0][1] < ranked[1][1]
    finally:
        store.close()
