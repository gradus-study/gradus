"""Document-language cache, position matching, type-index store."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    ExpandedQueries,
    deterministic_split,
)
from deeptutor.services.rag.pipelines.library_search.type_index import (
    TypeIndexLoader,
    index_path,
)

ROOT = Path(__file__).resolve().parents[3]
DIGEST = "b" * 64
INTENT = {"intent_id": "definition_probe", "intent_text": "define", "required_types": ["定义"]}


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
    fts = FulltextIndex(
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
    storage_dir = next(tmp_path.rglob("fulltext_index.sqlite3")).parent
    assert pipeline._document_languages[str(storage_dir)].loads == 3


def test_split_strips_compare_prefix_and_trailing_words() -> None:
    assert deterministic_split("比较 秩 和 零度") == ("秩", "零度")
    assert deterministic_split("eigenvalue vs. eigenvector?") == ("eigenvalue", "eigenvector")


def _builder():
    path = ROOT / "scripts" / "build_type_index.py"
    spec = importlib.util.spec_from_file_location("build_type_index", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _Labeller:
    def __init__(self, cost: float | None = 0.1) -> None:
        self.cost = cost
        self.calls: list[list[str]] = []

    async def label_chunks(self, texts: list[str]) -> SimpleNamespace:
        self.calls.append(list(texts))
        return SimpleNamespace(
            labels=[["定义", "不是类型"] for _ in texts],
            requests_used=1,
            input_tokens=5,
            output_tokens=None,
            cost=self.cost,
        )


def test_type_index_loader_requires_complete_matching_version(tmp_path: Path) -> None:
    pipeline = _pipeline(
        tmp_path, _filler_docs(3), config=_config(), judge=_Judge(), queries=["特征值"]
    )
    del pipeline
    storage_dir = next(tmp_path.rglob("fulltext_index.sqlite3")).parent
    builder = _builder()
    partial = builder.build_type_index(
        storage_dir=storage_dir,
        judge=_Labeller(),
        judge_model="m1",
        batch_size=1,
        stop_after_batches=1,
    )
    assert partial["complete"] is False
    assert TypeIndexLoader.load(storage_dir, "m1")[1] is None, "a partial index is not used"
    final = builder.build_type_index(storage_dir=storage_dir, judge=_Labeller(), judge_model="m1")
    assert final["usage"]["output_tokens"] is None, "unknown usage stays unknown"
    assert all(labels == ["定义"] for labels in final["labels"].values())
    version, labels = TypeIndexLoader.load(storage_dir, "m1")
    assert version == final["version"] and labels == final["labels"]
    assert TypeIndexLoader.load(storage_dir, "m2")[1] is None, (
        "another judge model is another version"
    )
    stored = json.loads(index_path(storage_dir, final["version"]).read_text(encoding="utf-8"))
    assert stored["complete"] is True
    assert not index_path(storage_dir, final["version"], partial=True).exists()


def test_builder_stops_at_the_cost_ceiling(tmp_path: Path) -> None:
    _pipeline(tmp_path, _filler_docs(4), config=_config(), judge=_Judge(), queries=["特征值"])
    storage_dir = next(tmp_path.rglob("fulltext_index.sqlite3")).parent
    labeller = _Labeller(cost=0.2)
    result = _builder().build_type_index(
        storage_dir=storage_dir, judge=labeller, judge_model="m1", batch_size=1, max_cost=0.3
    )
    assert result["complete"] is False
    assert len(labeller.calls) == 2


def test_builder_must_be_told_which_kb_to_label(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        _builder().main(["--storage-dir", str(tmp_path)])


# ---- second-round skip and chapter mapping ----

from deeptutor.services.rag.pipelines.library_search.position import (  # noqa: E402
    PositionRef,
    parse_position,
    position_matches,
)


def _ex(row_id: int, document: str, section: str | None, content: str) -> dict[str, Any]:
    return {
        "chunk_id": row_id,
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


def test_position_trace_records_the_mapping_method(tmp_path: Path) -> None:
    documents = _filler_docs(3)
    documents["ex.md"] = [_doc("ex.md", "第一章 习题", "2. 证明 结论。")]
    pipeline = _pipeline(tmp_path, documents, config=_config(), judge=_Judge(), queries=["特征值"])
    result = asyncio.run(pipeline.search("第一章习题第 2 题 特征值", "books", intent=INTENT))
    position = result["retrieval"]["trace"]["position"]
    assert position["method"] == {position["chunk_ids"][0]: "heading"}
