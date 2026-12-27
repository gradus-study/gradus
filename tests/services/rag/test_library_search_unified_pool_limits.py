"""Concept usage without a concept call, position parsing, type-index authorisation."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.position import PositionRef, parse_position
from deeptutor.services.rag.pipelines.library_search.type_index import index_path

from .test_library_search_unified_pool import INTENT, _builder, _config, _doc, _pipeline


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


def _storage(tmp_path: Path) -> Path:
    return next(tmp_path.rglob("fulltext_index.sqlite3")).parent


# ---- item 10 (m6): concept wait is traced, None without a concept call ---------


def test_concept_wait_is_none_without_a_concept_call(tmp_path: Path) -> None:
    pipeline = _pipeline(
        tmp_path,
        {"d.md": [_doc("d.md", "S", "特征值 段落")]},
        config=_config(),
        judge=_Judge(),
        queries=["特征值"],
    )
    result = asyncio.run(pipeline.search("特征值", "books", intent=INTENT))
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


# ---- items 2-5 (builder) -------------------------------------------------------


class _Labeller:
    def __init__(self, labels_of=lambda _text: ["定义"], cost: float | None = 0.01) -> None:
        self.labels_of = labels_of
        self.cost = cost
        self.calls: list[list[str]] = []

    async def label_chunks(self, texts: list[str]) -> SimpleNamespace:
        self.calls.append(list(texts))
        return SimpleNamespace(
            labels=[self.labels_of(text) for text in texts],
            requests_used=1,
            input_tokens=None,
            output_tokens=None,
            cost=self.cost,
        )


def _filler(tmp_path: Path, count: int) -> Path:
    documents = {f"f{i}.md": [_doc(f"f{i}.md", "S", f"特征值 段落 {i}")] for i in range(count)}
    _pipeline(tmp_path, documents, config=_config(), judge=_Judge(), queries=["特征值"])
    return _storage(tmp_path)


def test_builder_refuses_a_storage_dir_outside_the_named_kb(tmp_path: Path) -> None:
    storage = _filler(tmp_path, 1)
    base = tmp_path / "other_base"
    builder = _builder()
    (base / "books").mkdir(parents=True)
    code = builder.main(["--kb", "books", "--storage-dir", str(storage), "--kb-base-dir", str(base)])
    assert code == 2
    assert not (storage / "type_index").exists(), "no labelling started"


def test_builder_stops_after_the_unknown_cost_batch_cap(tmp_path: Path) -> None:
    storage = _filler(tmp_path, 4)
    labeller = _Labeller(cost=None)
    result = _builder().build_type_index(
        storage_dir=storage,
        judge=labeller,
        judge_model="m1",
        batch_size=1,
        unknown_cost_max_batches=2,
    )
    assert result["complete"] is False
    assert len(labeller.calls) == 2
    assert result["usage"]["cost"] is None
    assert index_path(storage, result["version"], partial=True).exists()


def test_builder_leaves_empty_labels_pending_and_never_completes(tmp_path: Path) -> None:
    storage = _filler(tmp_path, 4)
    labeller = _Labeller(labels_of=lambda text: [] if "段落 1" in text else ["定义"])
    result = _builder().build_type_index(
        storage_dir=storage, judge=labeller, judge_model="m1", batch_size=2
    )
    assert result["complete"] is False
    assert len(result["labels"]) == 3, "the empty answer is not stored as 其他"
    assert all(labels == ["定义"] for labels in result["labels"].values())
    assert not index_path(storage, result["version"]).exists(), "no complete index"


def test_builder_stops_on_a_batch_without_any_valid_label(tmp_path: Path) -> None:
    storage = _filler(tmp_path, 4)
    labeller = _Labeller(labels_of=lambda _text: ["not-a-type"])
    result = _builder().build_type_index(
        storage_dir=storage, judge=labeller, judge_model="m1", batch_size=2
    )
    assert result["complete"] is False
    assert len(labeller.calls) == 1
    assert result["labels"] == {}
    assert index_path(storage, result["version"], partial=True).exists()


def test_production_labeller_reports_unknown_input_tokens_as_none() -> None:
    builder = _builder()
    labeller = builder.JevTypeLabeller(LibrarySearchConfig())

    class _Fake:
        async def score(self, *args: Any, **kwargs: Any) -> JudgeResult:
            del args, kwargs
            return JudgeResult([1.0], requests_used=1, labels=[["定义"]], input_tokens=0, cost=0.01)

    labeller.judge = _Fake()
    batch = asyncio.run(labeller.label_chunks(["text"]))
    assert batch.input_tokens is None
    assert batch.cost == 0.01

