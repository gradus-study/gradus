# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.intent import ChunkType, RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.lanes import (
    LLMLaneQueryWriter,
)
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries
from tests._support.library_pipeline import FakeExpander, pipeline_config
from tests._support.library_search_service import SearchService
from tests._support.library_seed import seed_library

pytestmark = pytest.mark.usefixtures("library_search")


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


def _build(
    tmp_path: Path,
    library_search: SearchService,
    *,
    documents: dict[str, str | dict[str, Any]] | None = None,
    judge: Any | None = None,
) -> LibrarySearchPipeline:
    base = tmp_path / "knowledge_bases"
    label = library_search.fresh_label()
    passages = documents or {"seed.md": "seed evidence"}
    seed_library(base / "books", label, passages)
    return LibrarySearchPipeline(
        str(base),
        config=pipeline_config(),
        expander=FakeExpander([ExpandedQueries(["candidate"], "synthetic")]),
        judge=judge
        or _RecordingJudge(
            {"seed evidence": 2.5},
            {"seed evidence": ChunkType.DEFINITION},
        ),
    )


def test_top_k_and_block_ids_are_exported(tmp_path: Path, library_search: SearchService) -> None:
    judge = _RecordingJudge(
        {f"candidate-{index:02d}": 2.0 for index in range(12)},
        {f"candidate-{index:02d}": ChunkType.OTHER for index in range(12)},
    )
    pipeline = _build(
        tmp_path,
        library_search,
        documents={
            f"candidate-{index:02d}.md": {
                "text": f"candidate-{index:02d}",
                "passages": [{"text": f"candidate-{index:02d}", "block_ids": [f"block-{index}"]}],
            }
            for index in range(12)
        },
        judge=judge,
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


def test_bad_intent_and_top_k_clamp_are_explicit(
    tmp_path: Path, library_search: SearchService
) -> None:
    pipeline = _build(tmp_path, library_search)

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


def test_a_blank_question_with_a_bad_intent_reports_the_intent(
    tmp_path: Path, library_search: SearchService
) -> None:
    pipeline = _build(tmp_path, library_search)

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
