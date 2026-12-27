# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService
from deeptutor.services.rag.pipelines.library_search.chunk_types import (
    ChunkIdentity,
    ChunkTypeCache,
)
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType, RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import (
    JevJudge,
    JudgeResult,
    JudgeUnavailable,
)
from deeptutor.services.rag.pipelines.library_search.lanes import (
    LLMLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries


def _config(**overrides: Any) -> LibrarySearchConfig:
    values = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "SYNTHETIC_JEV_KEY",
        "jev_model": "synthetic/judge",
        "top_k": 10,
        "candidate_pool": 24,
        "max_queries": 2,
        "max_rounds": 1,
        "qgate_threshold": 2.0,
        "qgate_max_calls": 48,
        "judge_max_items": 24,
        "query_timeout_seconds": 1.0,
        "search_timeout_seconds": 10.0,
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)  # type: ignore[arg-type]


class _Expander:
    async def expand(self, original: str, *, max_queries: int):
        del max_queries
        return ExpandedQueries([original], "llm")


class _RecordingJudge:
    def __init__(
        self,
        scores: dict[str, float],
        types: dict[str, str | None],
        *,
        error: Exception | None = None,
        budget_exhausted: bool = False,
    ) -> None:
        self.scores = scores
        self.types = types
        self.error = error
        self.budget_exhausted = budget_exhausted
        self.calls: list[dict[str, Any]] = []

    def is_configured(self) -> bool:
        return True

    async def score(
        self,
        query: str,
        candidates: list[str],
        *,
        max_requests: int | None = None,
        **kwargs: Any,
    ) -> JudgeResult:
        self.calls.append(
            {
                "query": query,
                "candidates": list(candidates),
                "max_requests": max_requests,
                **kwargs,
            }
        )
        if self.error is not None:
            raise self.error
        flags = list(kwargs.get("type_flags") or [False] * len(candidates))
        return JudgeResult(
            [self.scores.get(candidate, 0.0) for candidate in candidates],
            requests_used=1,
            budget_exhausted=self.budget_exhausted,
            types=[
                self.types.get(candidate) if flags[index] else None
                for index, candidate in enumerate(candidates)
            ],
        )


def _document(*, key: str, digest: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": Path(key).name,
            "document_key": key,
            "source_digest": digest,
            "section": "Synthetic",
            "locator_kind": "section",
        },
    )


def _documents(path: Path, _kb_dir: Path) -> list[SimpleNamespace]:
    return [_document(key=path.name, digest="a" * 64, text="seed evidence")]


def _build(
    tmp_path: Path,
    *,
    config: LibrarySearchConfig | None = None,
    judge: Any | None = None,
) -> LibrarySearchPipeline:
    base = tmp_path / "knowledge_bases"
    raw = base / "books" / "raw"
    raw.mkdir(parents=True)
    source = raw / "seed.md"
    source.write_text("# Synthetic\n\nseed evidence", encoding="utf-8")
    fts = FulltextIndex(str(base), document_loader=_documents)
    pipeline = LibrarySearchPipeline(
        str(base),
        config=config or _config(),
        expander=_Expander(),
        judge=judge
        or _RecordingJudge(
            {"seed evidence": 2.5},
            {"seed evidence": ChunkType.DEFINITION},
        ),
        fts_pipeline=fts,
    )
    assert asyncio.run(pipeline.initialize("books", [str(source)]))
    return pipeline


def _row(text: str, *, bm25: float = 1.0, block_ids: list[str] | None = None) -> dict[str, Any]:
    return LibrarySearchPipeline._as_candidate(
        {
            "file_name": f"{text}.md",
            "document_key": f"{text}.md",
            "source_digest": "b" * 64,
            "page": None,
            "page_index": None,
            "page_label": None,
            "section": text,
            "locator_kind": "section",
            "content": text,
            "snippet": text,
            "score": bm25,
            "block_ids": list(block_ids or []),
        },
        "query",
    )


def _install_rows(pipeline: LibrarySearchPipeline, rows: list[dict[str, Any]]) -> None:
    def fake_fts(
        _storage_dir: Path,
        *,
        queries: list[str],
        per_query_limit: int,
        document_keys: list[str] | None,
    ) -> list[dict[str, Any]]:
        del queries, per_query_limit, document_keys
        return [dict(row) for row in rows]

    pipeline._fts_queries = fake_fts  # type: ignore[method-assign]


def _theorem_intent() -> RetrievalIntent:
    return RetrievalIntent(
        intent_id="work_proof",
        intent_text="写出定理及其证明",
        required_types=(ChunkType.THEOREM_STATEMENT, ChunkType.PROOF),
    )


def test_top_k_and_block_ids_are_exported(tmp_path: Path) -> None:
    judge = _RecordingJudge(
        {f"candidate-{index:02d}": 2.0 for index in range(12)},
        {f"candidate-{index:02d}": ChunkType.OTHER for index in range(12)},
    )
    pipeline = _build(tmp_path, judge=judge)
    _install_rows(
        pipeline,
        [
            _row(
                f"candidate-{index:02d}",
                bm25=float(12 - index),
                block_ids=[f"block-{index}"],
            )
            for index in range(12)
        ],
    )

    result = asyncio.run(pipeline.search("candidate", "books", top_k=10))

    assert result["retrieval"]["requested_top_k"] == 10
    assert result["retrieval"]["returned_count"] == 10
    assert "intent" not in result["retrieval"]
    assert "required_types" not in result["retrieval"]["qgate"]
    assert "qualified_max_score" not in result["retrieval"]["qgate"]
    assert "type_stats" not in result["retrieval"]
    assert len(result["sources"]) == 10
    assert all(isinstance(source["block_ids"], list) for source in result["sources"])
    assert result["sources"][0]["chunk_type"] is None
    assert result["sources"][0]["block_ids"] == ["block-0"]


def test_bad_intent_and_top_k_clamp_are_explicit(tmp_path: Path) -> None:
    pipeline = _build(tmp_path)
    _install_rows(pipeline, [_row("definition")])

    bad = asyncio.run(
        pipeline.search(
            "definition",
            "books",
            top_k=99,
            intent={"intent_id": "NOT VALID"},
        )
    )
    assert bad["error_type"] == "bad_intent"
    assert bad["sources"] == []
    assert bad["retrieval"]["requested_top_k"] == 20

    empty_query = asyncio.run(pipeline.search("", "books", top_k=99))
    assert empty_query["retrieval"]["requested_top_k"] == 20


def test_a_blank_question_with_a_bad_intent_reports_the_intent(tmp_path: Path) -> None:
    pipeline = _build(tmp_path)

    result = asyncio.run(pipeline.search("  ", "books", top_k=3, intent={"intent_id": "NOT VALID"}))

    assert result["error_type"] == "bad_intent"
    assert result["error"] == "library_search retrieval intent is invalid."
    assert result["sources"] == []
    assert result["retrieval"]["requested_top_k"] == 3


def test_llm_query_prompt_intent_line_and_legacy_prompt() -> None:
    class Client:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def complete(self, prompt: str, **_kwargs: Any) -> str:
            self.prompts.append(prompt)
            return '{"queries": ["definition"]}'

    client = Client()
    writer = LLMLaneQueryWriter("en", _config(), client)
    question = QueryText("definition theorem")
    asyncio.run(
        writer.propose(
            question,
            round_no=1,
            used=[],
            feedback=None,
            limit=1,
        )
    )
    legacy = client.prompts[0]
    asyncio.run(
        writer.propose(
            question,
            round_no=1,
            used=[],
            feedback=None,
            limit=1,
            intent=RetrievalIntent(
                intent_id="explain_definition",
                intent_text="Explain the definition",
                required_types=(ChunkType.DEFINITION,),
            ),
        )
    )
    typed = client.prompts[1]
    assert "Intent:" not in legacy
    intent_line = "Intent: Explain the definition; required chunk types: 定义"
    assert typed == f"{legacy}\n{intent_line}"


def test_cache_identity_change_causes_a_fresh_type_judgment(tmp_path: Path) -> None:
    cache = ChunkTypeCache(tmp_path, judge_model="judge")
    original = _row("same text")
    cache.put_many({ChunkIdentity.of(original): ChunkType.DEFINITION})
    changed = _row("same text")
    changed["content"] = "same text changed"
    assert cache.get_many([ChunkIdentity.of(changed)]) == {}
