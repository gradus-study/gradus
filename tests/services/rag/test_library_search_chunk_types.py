# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.index_probe import (
    latest_published_fulltext_index_version,
    latest_ready_provider_version,
)
from deeptutor.services.rag.index_versioning import list_kb_versions
from deeptutor.services.rag.pipelines.library_search import chunk_types as chunk_types_module
from deeptutor.services.rag.pipelines.library_search.chunk_types import (
    ChunkIdentity,
    ChunkTypeCache,
    NullChunkTypeCache,
)
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.coverage import audit_kb_coverage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline


def _candidate(*, text: str = "A theorem statement.", digest: str = "a" * 64) -> dict[str, Any]:
    return {
        "document_key": "book.md",
        "locator_kind": "section",
        "page_index": None,
        "section": "Theorem",
        "source_digest": digest,
        "content": text,
    }


def _section_document(*, key: str, digest: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": Path(key).name,
            "document_key": key,
            "source_digest": digest,
            "section": "Definition",
            "locator_kind": "section",
        },
    )


def _documents(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
    return [
        _section_document(
            key=path.name,
            digest="c" * 64,
            text="Alpha is a synthetic definition used by this test.",
        )
    ]


class _FakeJudge:
    def is_configured(self) -> bool:
        return True

    async def score(self, _query, candidates, **_kwargs):  # noqa: ANN001
        del candidates
        from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult

        return JudgeResult([2.0], requests_used=1, types=[ChunkType.DEFINITION])


def _build_kb(tmp_path: Path) -> tuple[LibrarySearchPipeline, Path, Path]:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    document = raw / "book.md"
    document.write_text("# Definition\n\nAlpha synthetic source.", encoding="utf-8")
    fts = FulltextIndex(str(base), document_loader=_documents)
    pipeline = LibrarySearchPipeline(
        str(base),
        config=LibrarySearchConfig(
            top_k=5,
            candidate_pool=8,
            max_queries=1,
            max_rounds=1,
            qgate_threshold=2.0,
        ),
        judge=_FakeJudge(),
        fts_pipeline=fts,
    )
    assert asyncio.run(pipeline.initialize("books", [str(document)]))
    version = latest_ready_provider_version(base / "books", "library_search")
    assert version is not None
    return pipeline, base / "books", Path(str(version["storage_path"]))


def test_chunk_identity_matches_source_digest_algorithm() -> None:
    candidate = _candidate()
    expected = hashlib.sha256(
        "book.md|section|None|Theorem|A theorem statement.".encode("utf-8", "replace")
    ).hexdigest()[:32]
    assert ChunkIdentity.of(candidate) == (expected, "a" * 64)


def test_cache_round_trip_records_model_and_ignores_invalid_values(
    tmp_path: Path,
) -> None:
    cache = ChunkTypeCache(
        tmp_path,
        judge_model="judge/model",
        clock=lambda: 123.5,
    )
    key = ChunkIdentity.of(_candidate())
    cache.put_many({key: ChunkType.THEOREM_STATEMENT, ("bad", "identity"): "not-a-type"})

    assert cache.get_many([key]) == {key: ChunkType.THEOREM_STATEMENT}
    with sqlite3.connect(cache.path) as connection:
        row = connection.execute(
            "SELECT chunk_type, judge_model, created_at FROM chunk_types"
        ).fetchone()
    assert row == (ChunkType.THEOREM_STATEMENT, "judge/model", 123.5)

    with sqlite3.connect(cache.path) as connection:
        connection.execute(
            """
            INSERT OR REPLACE INTO chunk_types (
                chunk_id,
                source_digest,
                chunk_type,
                judge_model,
                created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (key[0], key[1], "非法值", "judge/model", 200.0),
        )
        connection.commit()
    assert cache.get_many([key]) == {}


def test_cache_misses_when_content_or_source_digest_changes(tmp_path: Path) -> None:
    cache = ChunkTypeCache(tmp_path, judge_model="judge")
    original = _candidate()
    cache.put_many({ChunkIdentity.of(original): ChunkType.PROOF})

    changed_text = _candidate(text="Different content.")
    changed_digest = _candidate(digest="b" * 64)
    assert cache.get_many([ChunkIdentity.of(changed_text)]) == {}
    assert cache.get_many([ChunkIdentity.of(changed_digest)]) == {}


def test_cache_hits_for_same_model_and_inference_version(tmp_path: Path) -> None:
    key = ChunkIdentity.of(_candidate())
    cache = ChunkTypeCache(tmp_path, judge_model="judge/model")
    cache.put_many({key: ChunkType.DEFINITION})

    same = ChunkTypeCache(tmp_path, judge_model="judge/model")
    assert same.get_many([key]) == {key: ChunkType.DEFINITION}


def test_cache_misses_for_same_chunk_with_different_judge_model(
    tmp_path: Path,
) -> None:
    key = ChunkIdentity.of(_candidate())
    cache = ChunkTypeCache(tmp_path, judge_model="judge/model-a")
    cache.put_many({key: ChunkType.DEFINITION})

    different = ChunkTypeCache(tmp_path, judge_model="judge/model-b")
    assert different.get_many([key]) == {}


def test_cache_misses_when_type_inference_version_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = ChunkIdentity.of(_candidate())
    cache = ChunkTypeCache(tmp_path, judge_model="judge/model")
    cache.put_many({key: ChunkType.DEFINITION})
    monkeypatch.setattr(
        chunk_types_module,
        "TYPE_INFERENCE_VERSION",
        "single_choice_v2",
    )

    changed = ChunkTypeCache(tmp_path, judge_model="judge/model")
    assert changed.get_many([key]) == {}


def test_old_five_column_cache_table_is_direct_miss_without_migration(
    tmp_path: Path,
) -> None:
    cache = ChunkTypeCache(tmp_path, judge_model="judge/model")
    key = ChunkIdentity.of(_candidate())
    with sqlite3.connect(cache.path) as connection:
        connection.execute(
            """
            CREATE TABLE chunk_types (
                chunk_id TEXT NOT NULL,
                source_digest TEXT NOT NULL,
                chunk_type TEXT NOT NULL,
                judge_model TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY(chunk_id, source_digest)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO chunk_types (
                chunk_id,
                source_digest,
                chunk_type,
                judge_model,
                created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (key[0], key[1], ChunkType.DEFINITION, "judge/model", 1.0),
        )
        connection.commit()

    assert cache.get_many([key]) == {}
    assert cache.unavailable is False
    with sqlite3.connect(cache.path) as connection:
        columns = [
            str(row[1])
            for row in connection.execute("PRAGMA table_info(chunk_types)")
        ]
    assert columns == [
        "chunk_id",
        "source_digest",
        "chunk_type",
        "judge_model",
        "created_at",
    ]


def test_corrupt_cache_degrades_without_raising(tmp_path: Path) -> None:
    cache = ChunkTypeCache(tmp_path, judge_model="judge")
    cache.path.write_bytes(b"not a sqlite database")
    key = ChunkIdentity.of(_candidate())

    assert cache.get_many([key]) == {}
    cache.put_many({key: ChunkType.PROOF})
    assert cache.unavailable is True


def test_read_only_cache_degrades_without_raising(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = ChunkTypeCache(tmp_path, judge_model="judge")
    key = ChunkIdentity.of(_candidate())

    def readonly(_self):  # noqa: ANN001
        raise PermissionError("read-only directory")

    monkeypatch.setattr(ChunkTypeCache, "_connection", readonly)
    assert cache.get_many([key]) == {}
    cache.put_many({key: ChunkType.PROOF})
    assert cache.unavailable is True


def test_null_cache_never_stores(tmp_path: Path) -> None:
    cache = NullChunkTypeCache()
    key = ChunkIdentity.of(_candidate())
    cache.put_many({key: ChunkType.PROOF})
    assert cache.get_many([key]) == {}


def test_cache_file_is_separate_and_does_not_break_index_lifecycle(
    tmp_path: Path,
) -> None:
    pipeline, kb_dir, storage_dir = _build_kb(tmp_path)
    fts_path = storage_dir / "fulltext_index.sqlite3"
    fts_before = fts_path.read_bytes()
    cache = ChunkTypeCache(storage_dir, judge_model="judge")
    key = ChunkIdentity.of(_candidate())
    cache.put_many({key: ChunkType.THEOREM_STATEMENT})

    assert cache.path == storage_dir / "chunk_types.sqlite3"
    assert fts_path.read_bytes() == fts_before
    versions_before = list_kb_versions(kb_dir)
    assert audit_kb_coverage(kb_dir)["status"] == "complete"
    assert latest_ready_provider_version(kb_dir, "library_search") is not None
    assert latest_published_fulltext_index_version(kb_dir) is not None
    assert list_kb_versions(kb_dir) == versions_before

    backup = pipeline._backup_ready_index("books")
    assert backup is not None
    _storage, db_path, backup_dir, pages, existed = backup
    pipeline._restore_ready_index(
        db_path=db_path,
        backup_db=Path(backup_dir.name) / "fulltext_index.sqlite3",
        pages_path=storage_dir / "source_pages.json",
        pages_bytes=pages,
        pages_existed=existed,
    )
    backup_dir.cleanup()
    assert cache.get_many([key]) == {key: ChunkType.THEOREM_STATEMENT}
    assert audit_kb_coverage(kb_dir)["status"] == "complete"

    source = kb_dir / "raw" / "book.md"
    assert asyncio.run(pipeline.initialize("books", [str(source)]))
    rebuilt = latest_ready_provider_version(kb_dir, "library_search")
    assert rebuilt is not None
    rebuilt_dir = Path(str(rebuilt["storage_path"]))
    assert rebuilt_dir != storage_dir
    assert not (rebuilt_dir / "chunk_types.sqlite3").exists()
    assert audit_kb_coverage(kb_dir)["status"] == "complete"

    assert asyncio.run(pipeline.delete("books")) is True
    assert not storage_dir.exists()
    assert not rebuilt_dir.exists()


def test_search_and_stored_rows_preserve_block_ids(tmp_path: Path) -> None:
    pipeline, _kb_dir, _storage_dir = _build_kb(tmp_path)
    result = asyncio.run(pipeline.search("Alpha", "books"))
    assert isinstance(result["sources"][0]["block_ids"], list)

    row = {
        "chunk_id": 2,
        "file_name": "book.md",
        "document_key": "book.md",
        "source_digest": "c" * 64,
        "page": None,
        "page_index": None,
        "page_label": None,
        "section": "Adjacent",
        "locator_kind": "section",
        "content": "adjacent evidence",
        "snippet": "adjacent evidence",
        "score": 0.0,
        "block_ids": ["block-a", "block-b"],
    }
    candidate = LibrarySearchPipeline._as_candidate(row, "Alpha")
    assert candidate["block_ids"] == ["block-a", "block-b"]
    assert pipeline._source(candidate)["block_ids"] == ["block-a", "block-b"]
