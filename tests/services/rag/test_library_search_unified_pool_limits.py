"""Concept usage without a concept call and position parsing."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import math
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.position import PositionRef, parse_position
from tests._support.library_seed import seed_library

from .test_library_search_unified_pool import INTENT, _config, _Expander


class _Judge:
    configured = True

    def __init__(
        self, score: float = 1.0, *, exhausted: bool = False, per_request: int = 0
    ) -> None:
        self.score_value = score
        self.exhausted = exhausted
        self.per_request = per_request
        self.texts: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        del query, kwargs
        self.texts.extend(candidates)
        used = math.ceil(len(candidates) / self.per_request) if self.per_request else 1
        return JudgeResult(
            [self.score_value for _ in candidates],
            requests_used=used,
            budget_exhausted=self.exhausted,
            types=["定义" for _ in candidates],
            labels=[["定义"] for _ in candidates],
        )


def test_concept_wait_is_none_without_a_concept_call(tmp_path, library_search) -> None:
    base = tmp_path / "knowledge_bases"
    seed_library(
        base / "books",
        library_search.fresh_label(),
        {"d.md": "eigenvalue passage"},
    )
    pipeline = LibrarySearchPipeline(
        str(base),
        config=_config(),
        expander=_Expander(["eigenvalue"]),
        judge=_Judge(),
    )
    result = asyncio.run(pipeline.search("eigenvalue", "books", intent=INTENT))
    assert result["retrieval"]["concept_plan"]["status"] == "skipped"
    assert result["retrieval"]["concept_usage"]["llm_calls"] == 0


# ---- item 9: position parsing needs exercise context ----------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("第一章习题第 2 题", PositionRef(1, 2, None)),
        ("第1章 习题2", PositionRef(1, 2, None)),
        ("第十章习题第 3 题", PositionRef(10, 3, None)),
        ("第三章 习题 2.3 第 5 题", PositionRef(3, 5, None)),
        ("Exercise 3.B.5", PositionRef(3, 5, "B")),
        ("Chapter 2 exercise 5", PositionRef(2, 5, None)),
        ("exercise 5 of chapter 2", PositionRef(2, 5, None)),
    ],
)
def test_position_parser_positive(text: str, expected: PositionRef) -> None:
    assert parse_position(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "第二章习题第3节",
        "第三章 习题 2.3",
        "Explain exercise 1.5 of numpy",
        "exercise 2.5",
        "第一章第2题",
        "Chapter 2 exercise 5.3",
        "第二章第3节的定理",
    ],
)
def test_position_parser_negative(text: str) -> None:
    assert parse_position(text) is None
