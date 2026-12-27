# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.lanes import (
    LaneFeedback,
    LaneProposal,
    LaneQuery,
    LaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline

DIGEST = "a" * 64


class _RecordingJudge:
    configured = True

    def __init__(
        self,
        scorer: Any,
        *,
        requests_per_call: int = 1,
    ) -> None:
        self.scorer = scorer
        self.requests_per_call = requests_per_call
        self.calls: list[tuple[str, list[str]]] = []
        self.max_requests: list[int] = []

    def is_configured(self) -> bool:
        return True

    async def score(
        self,
        query: str,
        candidates: list[str],
        *,
        max_requests: int | None = None,
    ) -> JudgeResult:
        self.calls.append((query, list(candidates)))
        self.max_requests.append(int(max_requests or 0))
        scores = [float(self.scorer(text)) for text in candidates]
        return JudgeResult(
            scores,
            requests_used=min(
                int(max_requests or 0),
                self.requests_per_call,
            ),
        )


class _RoundWriter(LaneQueryWriter):
    def __init__(self, language: str, rounds: dict[int, list[str]]) -> None:
        self.language = language
        self.rounds = rounds

    @property
    def replaces_source_render(self) -> bool:
        return True

    async def propose(
        self,
        question: QueryText,
        *,
        round_no: int,
        used: list[LaneQuery],
        feedback: LaneFeedback | None,
        limit: int,
    ) -> LaneProposal:
        del question, used, feedback
        return LaneProposal(self.rounds.get(round_no, [])[:limit], "llm")


def _config(**overrides: object) -> LibrarySearchConfig:
    values = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "TEST_JEV_KEY",
        "top_k": 20,
        "candidate_pool": 24,
        "max_queries": 1,
        "max_rounds": 1,
        "qgate_threshold": 2.0,
        "qgate_max_calls": 48,
        "judge_max_items": 24,
        "search_timeout_seconds": 10.0,
        "final_jev_floor": 0.0,  # The floor has its own tests
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)  # type: ignore[arg-type]


def _node(name: str, index: int, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": name,
            "document_key": name,
            "source_digest": DIGEST,
            "section": f"section-{index}",
            "locator_kind": "section",
        },
    )


def _build_pipeline(
    tmp_path: Path,
    documents: dict[str, list[str]],
    *,
    config: LibrarySearchConfig | None = None,
    writers: dict[str, LaneQueryWriter] | None = None,
    judge: _RecordingJudge,
) -> tuple[LibrarySearchPipeline, Path]:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    paths: list[Path] = []
    for name in documents:
        path = raw / name
        path.write_text("source", encoding="utf-8")
        paths.append(path)

    def loader(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
        return [_node(path.name, index, text) for index, text in enumerate(documents[path.name])]

    fts = FulltextIndex(str(base), document_loader=loader)
    assert asyncio.run(fts.initialize("books", [str(path) for path in paths]))
    pipeline = LibrarySearchPipeline(
        str(base),
        config=config or _config(),
        lane_writers=writers or {},
        judge=judge,
        fts_pipeline=fts,
    )
    return pipeline, base / "books" / "version-1" / "fulltext_index.sqlite3"


def _single_lane_writers(
    language: str,
    rounds: dict[int, list[str]],
) -> dict[str, LaneQueryWriter]:
    return {language: _RoundWriter(language, rounds)}


def test_adjacent_chunks_do_not_cross_documents_or_precede_first_chunk(
    tmp_path: Path,
) -> None:
    documents = {
        "a.md": ["a0", "a1", "a2"],
        "b.md": ["b0", "b1"],
    }
    pipeline, db_path = _build_pipeline(
        tmp_path,
        documents,
        judge=_RecordingJudge(lambda _text: 0.0),
    )
    del pipeline
    anchors = [
        storage.search_database(db_path, query, top_k=10)[0] for query in ("a0", "a1", "a2", "b0")
    ]

    rows = storage.adjacent_chunks(db_path, anchors)
    by_anchor: dict[int, set[tuple[str, str]]] = {}
    for row in rows:
        by_anchor.setdefault(row["anchor_index"], set()).add((row["side"], row["content"]))

    assert by_anchor[0] == {("next", "a1")}
    assert by_anchor[1] == {("prev", "a0"), ("next", "a2")}
    assert by_anchor[2] == {("prev", "a1")}
    assert by_anchor[3] == {("next", "b1")}
    assert all(row["score"] == 0.0 for row in rows)
    assert all(row["snippet"] == row["content"][:240] for row in rows)
