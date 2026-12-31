"""Concept round limits (offline): outage, single-concept plan, decomposer fallback, soft seat, book scope,
round-two budget, figure reserve, 'Problems' stop, wire fields, traces, dedupe.

Reuses the frozen gate fixtures (loaded by path, read only).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sqlite3
import sys
from typing import Any

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.retrieval_search_v6_contract import RetrievalSearchV6Request
from deeptutor.adapters.tm_service.retrieval_service import (
    KbSearchPort,
    TmRetrievalService,
)
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent
from deeptutor.services.rag.pipelines.library_search.judge import JudgeUnavailable
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.position import ExerciseHeaderLocator
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    ConceptDecomposer,
    ConceptPlan,
)

ROOT = Path(__file__).resolve().parents[3]
GATES = ROOT / "tests" / "acceptance" / "cross_chapter_concepts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


C = _load("concept_gate_round_limits", GATES / "test_cross_chapter_concepts_concept.py")
c1 = C.c1
pytestmark = pytest.mark.usefixtures("library_search")


# ---- 1. JEV outage with a multi-concept plan -----------------------------------------


# ---- A one-concept plan is the old single-chapter path ------------------------


def _s1_docs() -> dict[str, list[Any]]:
    rows = []
    page = 0
    for tag in ("甲", "乙", "丙", "丁"):
        for i in range(24):
            rows.append(c1.doc("b.md", None, f"线性 {tag} 第{i}段 lane", page_index=page))
            page += 1
    for i in range(30):
        rows.append(c1.doc("b.md", None, f"特征值 矩阵 第{i}段 concept", page_index=page))
        page += 1
    return {"b.md": rows}


# ---- 3. decomposer failure: split only for comparisons -------------------------------


class _Down:
    async def complete(self, prompt: str, **kwargs: Any) -> str:
        raise RuntimeError("down")


def _plan(question: str, intent_id: str) -> ConceptPlan:
    intent = RetrievalIntent.from_mapping(
        {"intent_id": intent_id, "intent_text": "x", "required_types": ["定义"]}
    )
    return asyncio.run(
        ConceptDecomposer.run(
            question, intent=intent, llm_client=_Down(), multi_concept=False, timeout_seconds=1.0
        )
    )


def test_deterministic_split_applies_only_to_comparisons() -> None:
    assert _plan("比较 特征值 与 秩", "concept_compare").status == "fallback_split"
    assert _plan("比较 特征值 与 秩", "definition_probe").status == "failed"


def test_repeated_concept_names_are_deduplicated() -> None:
    raw = (
        '{"concepts": [{"concept": "甲", "queries": ["甲 x"]}, {"concept": "甲", "queries": ["甲 y"]},'
        ' {"concept": "乙", "queries": ["乙 x"]}]}'
    )
    parsed = ConceptDecomposer.parse_with_sub_questions(raw)
    assert parsed is not None and parsed[0] == ("甲", "乙") and parsed[1]["甲"] == ("甲 x",)


# ---- 5. book scope = lane books + every concept pool's books --------------------------


# ---- 6. round two has its own end -----------------------------------------------------

QUESTION = "比较 本征 性质 和 线性 的 关系"


def _rows() -> list[Any]:
    rows = [
        c1.doc("cha.md", None, f"本征 性质 特征值 第{i} 段 要点", page_index=i) for i in range(60)
    ]
    rows += [c1.doc("cha.md", None, f"线性 核 第{i} 段 说明", page_index=70 + i) for i in range(3)]
    rows += [c1.doc("cha.md", None, "所谓 特征值 称为 矩阵 的 数 说明", page_index=90)]
    return rows


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    search_timeout: float,
    advances: dict[int, float],
):
    clock = C.FakeClock()
    C.install_clock(monkeypatch, clock)
    state = {"calls": 0}

    def on_call() -> None:
        state["calls"] += 1
        clock.advance(advances.get(state["calls"], 0.0))

    rig = C.build_rig(
        tmp_path,
        {"cha.md": _rows()},
        question=QUESTION,
        config=C.make_config(search_timeout_seconds=search_timeout, **{C.config_knob_cover(): 1.3}),
        concept_replies=[c1.concept_reply({"特征值": ["本征 性质"], "线性": ["线性 核"]})],
        sub_scores={"特征值": 1.1, "线性": 3.0},
        on_call=on_call,
    )
    result = C.run_search(rig, QUESTION, C.INTENT_CONCEPT)
    return rig, C.trace_of(result)["concept_coverage"]


# ---- 7. the figure reserve stays out of round one -------------------------------------


def test_round_one_leaves_the_figure_reserve(tmp_path: Path) -> None:
    rig = C.build_rig(
        tmp_path,
        C.two_concept_documents(),
        question=C.QUESTION_TWO,
        config=C.make_config(qgate_max_calls=5),
        concept_replies=[c1.concept_reply(C.CONCEPTS_TWO)],
    )
    result = C.run_search(rig, C.QUESTION_TWO, C.INTENT_CONCEPT)
    assert result["retrieval"]["judge_requests"] <= 5 - LibrarySearchPipeline.FIGURE_REQUEST_RESERVE


# ---- 8. a 'Problems' heading ends an exercise section --------------------------------


def _locator(rows: list[tuple[int, int, str]]) -> ExerciseHeaderLocator:
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE chunks (id INTEGER, file_name TEXT, document_key TEXT, source_digest TEXT, page TEXT, "
        "page_label TEXT, page_index INTEGER, section TEXT, locator_kind TEXT, content TEXT, block_ids TEXT, "
        "page_source TEXT, alignment_score REAL, alignment_method TEXT, reference_text TEXT)"
    )
    for chunk_id, page_index, content in rows:
        connection.execute(
            "INSERT INTO chunks VALUES (?, 'f', 'd.md', 'x', ?, ?, ?, '', 'page', ?, '[]', NULL, NULL, NULL, '')",
            (chunk_id, str(page_index), str(page_index), page_index, content),
        )
    return ExerciseHeaderLocator(connection)


def test_problems_heading_ends_the_exercise_section() -> None:
    locator = _locator(
        [
            (1, 1, "5 EXERCISES\n1. Prove a."),
            (2, 2, "2. Prove b."),
            (3, 3, "text\n6 Problems\n1. Show c."),
            (4, 4, "2. Show d."),
            (5, 5, "3. Show e."),
        ]
    )
    row = lambda i, text: {"chunk_id": i, "document_key": "d.md", "content": text}  # noqa: E731
    assert "EXERCISES" in locator.header(row(2, "2. Prove b."))
    assert locator.header(row(4, "2. Show d.")) == ""
    assert locator.header(row(5, "3. Show e.")) == ""


# ---- 9. wire fields -------------------------------------------------------------------


class _Searcher(KbSearchPort):
    def __init__(self, scoped_sources: list[Any]) -> None:
        self.calls: list[dict[str, Any]] = []
        self.scoped_sources = scoped_sources

    async def search(
        self, *, kb_name: str, query: str, top_k: int, intent: Any, **options: Any
    ) -> dict[str, Any]:
        self.calls.append(dict(options))
        sources = self.scoped_sources if "document_keys" in options else [{"chunk_id": "x"}]
        return {"sources": sources, "retrieval": {}}


def _request(**extra: Any) -> RetrievalSearchV6Request:
    return RetrievalSearchV6Request(
        schema_version="dt.retrieval_search.v6",
        material_kind="reference",
        grant="g",
        user_id="u",
        turn_id="t",
        kb_names=["kb"],
        query="q",
        **extra,
    )


def test_prefer_document_ids_falls_back_to_the_unscoped_search(monkeypatch) -> None:
    service = TmRetrievalService.__new__(TmRetrievalService)
    service._searcher = _Searcher([])
    monkeypatch.setattr(
        service, "_paths_for_document_ids", lambda _resource, document_ids: document_ids
    )
    result = asyncio.run(
        service._search_selected(
            _request(prefer_document_ids=["id-a"], exclude_chunk_ids=["c1"]), "kb", 10, None
        )
    )
    assert [sorted(call) for call in service._searcher.calls] == [
        ["document_keys", "exclude_chunk_ids"],
        ["exclude_chunk_ids"],
    ]
    assert result["retrieval"]["book_scope_fallback"] is True
    kept = TmRetrievalService.__new__(TmRetrievalService)
    kept._searcher = _Searcher([{"chunk_id": "y"}])
    monkeypatch.setattr(
        kept, "_paths_for_document_ids", lambda _resource, document_ids: document_ids
    )
    result = asyncio.run(
        kept._search_selected(_request(prefer_document_ids=["id-a"]), "kb", 10, None)
    )
    assert len(kept._searcher.calls) == 1 and "book_scope_fallback" not in result["retrieval"]


def test_wire_fields_have_per_item_caps() -> None:
    _request(exclude_chunk_ids=["a" * 256], prefer_document_ids=["b" * 256])
    with pytest.raises(ValidationError):
        _request(exclude_chunk_ids=["a" * 257])
    with pytest.raises(ValidationError):
        _request(prefer_document_ids=["b" * 257])


def test_exclusion_covers_windows_and_the_final_sources(tmp_path: Path) -> None:
    rig = C.build_rig(tmp_path, C.two_concept_documents(), question="特征值", concept_client=False)
    first = C.run_search(rig, "特征值", C.INTENT_DEFINITION)
    ids = [s["chunk_id"] for s in first["sources"] if s.get("chunk_id")]
    assert ids
    again = C.run_search(rig, "特征值", C.INTENT_DEFINITION, exclude_chunk_ids=ids)
    for source in again["sources"]:
        assert source.get("chunk_id") not in ids
        assert not set(source.get("window_of") or ()) & set(ids)


# ---- 10 + 11. extra_requests in the traces; rewrite usage ----------------------------
