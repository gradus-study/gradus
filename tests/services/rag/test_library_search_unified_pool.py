"""Document-language cache and position matching."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.document_parsing import LibraryDocumentParser
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    ExpandedQueries,
    deterministic_split,
)

DIGEST = "b" * 64
INTENT = {"intent_id": "definition_probe", "intent_text": "define", "required_types": ["定义"]}
pytestmark = pytest.mark.usefixtures("library_search")


class _Judge:
    configured = True

    def __init__(self, score_of=lambda _text: 1.0) -> None:
        self.score_of = score_of
        self.texts: list[str] = []

    def is_configured(self) -> bool:
        return True

    async def score(self, query: str, candidates: list[str], **kwargs: Any) -> JudgeResult:
        del query, kwargs
        self.texts.extend(candidates)
        labels = [["定义"] for _ in candidates]
        return JudgeResult(
            [self.score_of(text) for text in candidates],
            requests_used=1,
            types=["定义" for _ in candidates],
            labels=labels,
        )


class _Expander:
    def __init__(self, queries: list[str]) -> None:
        self.queries = queries

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        del original, max_queries
        return ExpandedQueries(list(self.queries), "llm")


def _doc(key: str, section: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        metadata={
            "file_name": key,
            "document_key": key,
            "source_digest": DIGEST,
            "source_schema_version": 1,
            "section": section,
        },
    )


def _pipeline(
    tmp_path: Path,
    documents: dict[str, list[SimpleNamespace]],
    *,
    config: LibrarySearchConfig,
    judge: _Judge,
    queries: list[str],
    disciplines: dict[str, str] | None = None,
) -> LibrarySearchPipeline:
    raw = tmp_path / "knowledge_bases" / "books" / "raw"
    raw.mkdir(parents=True)
    from tests.services.rag._rag_index_support import path_label

    (tmp_path / "knowledge_bases" / "books" / "metadata.json").write_text(
        json.dumps({"library_search_label": path_label(tmp_path / "knowledge_bases" / "books")}),
        encoding="utf-8",
    )
    if disciplines is not None:
        # A usable catalog is what turns the flow into discipline rounds; without one the
        # single-chapter path keeps its pool_full stop.
        (tmp_path / "knowledge_bases" / "books" / "doc_meta.json").write_text(
            json.dumps(
                {key: {"discipline": value} for key, value in disciplines.items()},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    paths = []
    for name in documents:
        path = raw / name
        path.write_bytes(b"fake")
        paths.append(str(path))
    fts = LibraryDocumentParser(
        str(tmp_path / "knowledge_bases"),
        document_loader=lambda path, _kb: list(documents.get(path.name, [])),
    )
    pipeline = LibrarySearchPipeline(
        str(tmp_path / "knowledge_bases"),
        config=config,
        expander=_Expander(queries),
        judge=judge,
        fts_pipeline=fts,
    )
    assert asyncio.run(pipeline.initialize("books", paths))
    return pipeline


def _config(**overrides: Any) -> LibrarySearchConfig:
    values: dict[str, Any] = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "UNUSED_KEY",
        "per_query_limit": 60,
        "max_queries": 4,
        "max_rounds": 2,
        "qgate_max_calls": 200,
        "judge_max_items": 36,
        "search_timeout_seconds": 30.0,
        "trace_enabled": True,
        "final_jev_floor": 0.0,  # the floor has its own tests
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)


def _filler_docs(count: int) -> dict[str, list[SimpleNamespace]]:
    docs = {}
    for index in range(count):
        key = f"f{index:02d}.md"
        docs[key] = [_doc(key, f"第{index}节", "特征值 " * (count - index) + f"条目{index}")]
    return docs


def test_document_language_is_loaded_once_per_document(tmp_path: Path) -> None:
    documents = _filler_docs(3)
    pipeline = _pipeline(tmp_path, documents, config=_config(), judge=_Judge(), queries=["特征值"])
    asyncio.run(pipeline.search("特征值", "books", intent=INTENT, document_keys=list(documents)))
    asyncio.run(
        pipeline.search("特征值 条目", "books", intent=INTENT, document_keys=list(documents))
    )
    storage_dir = tmp_path / "knowledge_bases" / "books"
    assert pipeline._document_languages[str(storage_dir)].loads == 3


def test_split_strips_compare_prefix_and_trailing_words() -> None:
    assert deterministic_split("比较 秩 和 零度") == ("秩", "零度")
    assert deterministic_split("eigenvalue vs. eigenvector?") == ("eigenvalue", "eigenvector")


# ---- second-round skip and chapter mapping ----

from deeptutor.services.rag.pipelines.library_search.position import (  # noqa: E402
    PositionRef,
    parse_position,
    position_matches,
)
from tests._support.library_seed import seed_library


def _ex(row_id: int, document: str, section: str | None, content: str) -> dict[str, Any]:
    return {
        "chunk_id": row_id,
        "ordinal": row_id,
        "document_key": document,
        "section": section,
        "content": content,
    }


def test_numbered_line_maps_xiti_and_exercises_lines_to_chapter() -> None:
    rows = [
        _ex(10, "ode.pdf", None, "习题 2.3\n1. 验证下列方程\n3. 求解"),
        _ex(11, "ode.pdf", None, "习题 3.1\n3. 另一章"),
        _ex(20, "ladr.pdf", None, "Exercises 3B\n5 Suppose"),
        _ex(21, "ladr.pdf", None, "Exercises 3C\n5 Suppose"),
    ]
    zh = position_matches(rows, PositionRef(2, 3, None))
    assert [(row["chunk_id"], method) for row, method in zh] == [(10, "numbered_line")]
    labelled = position_matches(rows, parse_position("Exercise 3.B.5"))
    assert [(row["chunk_id"], method) for row, method in labelled] == [(20, "numbered_line")]


def test_run_order_maps_unnumbered_exercise_runs_per_document() -> None:
    rows = [
        _ex(100, "rudin.md", "EXERCISES", "# EXERCISES\n1. If r is rational"),
        _ex(101, "rudin.md", "EXERCISES", "2. Prove that there is no rational number"),
        _ex(150, "rudin.md", "EXERCISES", "# EXERCISES\n1. Chapter two first"),
        _ex(151, "rudin.md", "EXERCISES", "2. chapter two second"),
        _ex(152, "rudin.md", "EXERCISES", "3. chapter two third"),
        _ex(300, "other.md", "第一章 习题", "1. 有章号的书"),
    ]
    first = position_matches(rows, PositionRef(1, 2, None))
    assert [(row["chunk_id"], method) for row, method in first] == [
        (101, "run_order"),
        (100, "run_order"),
        (300, "heading"),
    ]
    second = position_matches(rows, PositionRef(2, 3, None))
    assert [row["chunk_id"] for row, _method in second] == [152, 150, 151]
    assert position_matches(rows, PositionRef(3, 1, None)) == [], "no third run, nothing guessed"


def test_run_order_is_not_used_when_the_document_numbers_its_chapters() -> None:
    rows = [
        _ex(1, "zh.md", "习题", "习题 2.1\n1. 第二章"),
        _ex(5, "zh.md", "习题", "习题\n1. 无章号的一节"),
    ]
    assert position_matches(rows, PositionRef(1, 1, None)) == []


def test_position_trace_records_the_mapping_method(tmp_path: Path, library_search) -> None:
    documents = _filler_docs(3)
    documents["ex.md"] = [_doc("ex.md", "第一章 习题", "2. 证明 结论。")]
    passages = {
        name: {
            "text": "\n".join(row.text for row in rows),
            "passages": [
                {
                    "text": row.text,
                    "section": row.metadata["section"],
                    "page_index": index,
                }
                for index, row in enumerate(rows)
            ],
        }
        for name, rows in documents.items()
    }
    base = tmp_path / "knowledge_bases"
    seed_library(base / "books", library_search.fresh_label(), passages)
    pipeline = LibrarySearchPipeline(
        str(base),
        config=_config(),
        expander=_Expander(["特征值"]),
        judge=_Judge(),
    )
    result = asyncio.run(pipeline.search("第一章习题第 2 题 特征值", "books", intent=INTENT))
    position = result["retrieval"]["trace"]["position"]
    assert position["method"] == {position["chunk_ids"][0]: "heading"}
