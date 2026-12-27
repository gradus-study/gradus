"""JEV floor, AND-before-OR normalization, content dedup, book-aware figure seats."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path
import sqlite3

import pytest

from deeptutor.services.rag.pipelines.library_search.config import (
    DEFAULT_FINAL_JEV_FLOOR,
    FINAL_JEV_FLOOR_ENV,
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.figure_locator import merge_reserved
from deeptutor.services.rag.pipelines.library_search.final_sources import (
    apply_final_floor,
    content_hash,
    dedup_by_content,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.unified_pool import phase_normalized

# ----------------------------------------------------------------- JEV floor


def test_floor_default_is_off_env_enables_and_range(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FINAL_JEV_FLOOR_ENV, raising=False)
    assert DEFAULT_FINAL_JEV_FLOOR == 0.0 and LibrarySearchConfig.from_env().final_jev_floor == 0.0
    assert LibrarySearchConfig().final_jev_floor == 0.0
    monkeypatch.setenv(FINAL_JEV_FLOOR_ENV, "1.3")
    assert LibrarySearchConfig.from_env().final_jev_floor == 1.3
    with pytest.raises(ValueError):
        LibrarySearchConfig(final_jev_floor=9.0)


def test_apply_final_floor_drops_without_padding_and_unjudged_never_displace_judged() -> None:
    rows = [{"score": 0.9}, {"score": 0.5}, {"score": 0.49}, {"score": None}, {"score": 0.1}]
    assert [r["score"] for r in apply_final_floor(rows, 0.5)] == [0.9, 0.5]
    assert len(apply_final_floor(rows, 0.0)) == 5  # off
    # nothing judged at all: nothing to compare, the floor does not act
    unjudged = [{"score": None}, {"score": None}]
    assert apply_final_floor(unjudged, 1.3) == unjudged
    # never empty: all judged rows below the floor leave the input untouched
    low = [{"score": 0.2}, {"score": 0.1}]
    assert apply_final_floor(low, 1.3) == low


# ---------------------------------------------------------------- content dedup


def test_dedup_keeps_first_identical_text_on_one_page() -> None:
    a = {"document_key": "d", "page_index": 3, "content": "Alpha  beta\nGamma", "n": 1}
    b = {"document_key": "d", "page_index": 3, "content": "alpha beta gamma", "n": 2}
    c = {"document_key": "d", "page_index": 4, "content": "alpha beta gamma", "n": 3}
    d = {"document_key": "e", "page_index": 3, "content": "alpha beta gamma", "n": 4}
    assert [r["n"] for r in dedup_by_content([a, b, c, d])] == [1, 3, 4]
    assert content_hash("A b") == content_hash("a  B")


# ----------------------------------------------- AND before OR normalization


def test_phase_normalized_keeps_and_rows_ahead_of_or_rows() -> None:
    # the ode-10 shape: AND rows 28-29, OR-fill rows up to 34 in a large index
    norms = phase_normalized([29.0, 28.0, 34.0, 33.0, 20.0], ["AND", "AND", "OR", "OR", "OR"])
    assert min(norms[:2]) > max(norms[2:])
    assert norms[0] == 1.0 and norms[2] > norms[3] > norms[4]
    # no stage information or a single phase: plain score / max
    assert phase_normalized([4.0, 2.0], [None, None]) == [1.0, 0.5]
    assert phase_normalized([4.0, 2.0], ["OR", "OR"]) == [1.0, 0.5]


def test_search_database_marks_the_match_stage(tmp_path: Path) -> None:
    path = tmp_path / "s.sqlite3"
    connection = storage.create_database(path)
    try:
        for key, text in {"a": "alpha beta", "b": "alpha only", "c": "beta only"}.items():
            storage.replace_document(
                connection,
                document_key=key,
                chunks=[
                    {
                        "document_key": key,
                        "source_digest": "d" * 64,
                        "file_name": key,
                        "page_index": None,
                        "page": None,
                        "section": "s",
                        "locator_kind": "section",
                        "content": text,
                    }
                ],
            )
        connection.commit()
    finally:
        connection.close()
    rows = storage.search_database(path, "alpha beta", top_k=3)
    stages = {r["document_key"]: r["match_stage"] for r in rows}
    assert stages["a"] == "AND" and stages["b"] == "OR" and stages["c"] == "OR"
    assert rows[0]["document_key"] == "a"
    with sqlite3.connect(path) as c:
        assert c.execute("select count(*) from chunks").fetchone()[0] == 3


# ------------------------------------------------------------ figure seats


def test_merge_reserved_orders_books_by_pool_rank_not_alphabet() -> None:
    # the target book sorts last alphabetically but is first in the FTS ranking
    rows = [
        {"document_key": f"a{b:02d}", "chunk_id": i * 100 + b, "page_index": i}
        for b in range(94)
        for i in range(2)
    ]
    rows += [{"document_key": "zz-target", "chunk_id": 9999, "page_index": 3, "_book_rank": 1}]
    merged = merge_reserved([], rows, limit=8)
    assert merged[0]["document_key"] == "zz-target"
    # books without a rank follow, by document key; ranked books go first by rank
    ranked = [
        {"document_key": d, "chunk_id": n, "page_index": 0, "_book_rank": r}
        for n, (d, r) in enumerate([("b", 5), ("a", 9), ("c", 2)])
    ]
    assert [r["document_key"] for r in merge_reserved([], ranked, limit=3)] == ["c", "b", "a"]


def test_merge_reserved_deals_round_robin_two_chunks_per_page() -> None:
    rows = [
        {"document_key": "x", "chunk_id": i, "page_index": 0, "_book_rank": 1} for i in range(5)
    ]
    rows += [
        {"document_key": "y", "chunk_id": 50 + i, "page_index": 0, "_book_rank": 2}
        for i in range(5)
    ]
    merged = merge_reserved([], rows, limit=8)
    assert [r["document_key"] for r in merged] == [
        "x",
        "y",
        "x",
        "y",
    ]  # 2 per page per book, round-robin
    greedy = [{"document_key": "a", "chunk_id": i, "page_index": i} for i in range(20)]
    greedy += [{"document_key": "z", "chunk_id": 99, "page_index": 0}]
    assert "z" in [r["document_key"] for r in merge_reserved([], greedy, limit=8)]


def test_merge_reserved_prefers_the_scoped_book_and_keeps_position_rows_first() -> None:
    pos = [{"document_key": "p", "chunk_id": 1}]
    rows = [{"document_key": "a", "chunk_id": i, "page_index": i} for i in range(4)]
    rows += [{"document_key": "x", "chunk_id": 9, "page_index": 0}]
    merged = merge_reserved(pos, rows, limit=4, preferred_documents=["x"])
    assert merged[0]["document_key"] == "p"
    assert [r["document_key"] for r in merged[1:]] == ["x"]
    assert merge_reserved(pos, rows, limit=0) == []


def test_dedup_joins_two_copies_of_one_file_but_not_two_books() -> None:
    def row(n: int, key: str, digest: str, page: int = 3, text: str = "Alpha beta") -> dict:
        return {
            "n": n,
            "document_key": key,
            "source_digest": digest,
            "page_index": page,
            "content": text,
        }

    rows = [
        row(1, "b.pdf", "same"),
        row(2, "a.pdf", "same"),
        row(3, "other.pdf", "different"),
        row(4, "a.pdf", "same", page=4),
        row(5, "a.pdf", "same", text="Gamma"),
    ]
    assert [r["n"] for r in dedup_by_content(rows)] == [1, 3, 4, 5]
