"""Concept trace (offline): decomposition scope, bridge rows, definition variants in
round one, per-row owner and basis.

Reuses the frozen gate fixtures (loaded by path, read only).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search.concept_rounds import ConceptCoverage
from deeptutor.services.rag.pipelines.library_search.config import (
    CONCEPT_DECOMPOSE_SCOPE_ENV,
    LibrarySearchConfig,
)
from deeptutor.services.rag.pipelines.library_search.query_expander import ConceptPlan

ROOT = Path(__file__).resolve().parents[3]
GATES = ROOT / "tests" / "acceptance" / "cross_chapter_concepts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


C = _load("concept_gate_trace", GATES / "test_cross_chapter_concepts_concept.py")
c1 = C.c1


# ---- decomposition scope -------------------------------------------------------------------------------


def test_decompose_scope_default_env_and_validation() -> None:
    assert LibrarySearchConfig().concept_decompose_scope == "compare"
    assert (
        LibrarySearchConfig.from_env({CONCEPT_DECOMPOSE_SCOPE_ENV: "ALL"}).concept_decompose_scope
        == "all"
    )
    assert (
        LibrarySearchConfig.from_env({CONCEPT_DECOMPOSE_SCOPE_ENV: "bogus"}).concept_decompose_scope
        == "compare"
    )
    with pytest.raises(ValueError):
        LibrarySearchConfig(concept_decompose_scope="bogus")


def _lane_docs() -> dict[str, list[Any]]:
    rows, page = [], 0
    for tag in ("甲", "乙", "丙", "丁"):
        for i in range(24):
            rows.append(c1.doc("b.md", None, f"线性 {tag} 第{i}段 lane", page_index=page))
            page += 1
    for i in range(30):
        rows.append(c1.doc("b.md", None, f"特征值 矩阵 第{i}段 concept", page_index=page))
        page += 1
    return {"b.md": rows}


def _run(tmp_path: Path, *, with_client: bool, intent: dict[str, Any], scope: str | None = None):
    question = "线性 甲 的 关系"
    overrides: dict[str, Any] = {} if scope is None else {"concept_decompose_scope": scope}
    rig = C.build_rig(
        tmp_path,
        _lane_docs(),
        question=question,
        concept_replies=[c1.concept_reply({"特征值": ["特征值 矩阵"]})] if with_client else None,
        concept_client=with_client,
        writer_replies=['{"queries": ["线性 乙"]}'] * 8,
        whole=lambda text: 1.8,
        config=c1.make_config(candidate_pool=72, top_k=10, per_query_limit=24, **overrides),
    )
    result = C.run_search(rig, question, intent)
    trace = C.trace_of(result)
    return rig, result, trace


def _signature(rig: Any, result: Any, trace: Any) -> tuple[Any, ...]:
    return (
        rig.judge.requests,
        sorted({t for r in rig.judge.records for t in r["texts"]}),
        [s["text"] for s in result["sources"]],
        result["retrieval"]["queries"],
        result["retrieval"]["candidate_count"],
        trace.get("round2"),
    )


@pytest.mark.parametrize(
    "intent",
    [
        C.INTENT_DEFINITION,
        {"intent_id": "exercise_probe", "intent_text": "x", "required_types": ["习题"]},
    ],
)
def test_non_compare_intent_takes_the_default_single_decomposition_path(
    tmp_path: Path, intent: dict[str, Any]
) -> None:
    with_client = _run(tmp_path / "with", with_client=True, intent=intent)
    without = _run(tmp_path / "without", with_client=False, intent=intent)
    assert with_client[0].concept.calls == 0, "no decomposition call"
    assert _signature(*with_client) == _signature(*without)
    assert with_client[1]["retrieval"]["concept_plan"]["status"] == "skipped"


def test_scope_all_decomposes_other_intents_and_compare_always_does(tmp_path: Path) -> None:
    rig, result, _trace = _run(
        tmp_path / "all", with_client=True, intent=C.INTENT_DEFINITION, scope="all"
    )
    assert rig.concept.calls == 1 and result["retrieval"]["concept_plan"]["status"] == "used"
    rig, result, _trace = _run(tmp_path / "cmp", with_client=True, intent=C.INTENT_CONCEPT)
    assert rig.concept.calls == 1 and result["retrieval"]["concept_plan"]["status"] == "used"


# ---- per-row trace ---------------------------------------------------------------


# ---- round-one queries and exclusions -------------------------------------------------------------------------------


def test_round_one_queries_include_the_definition_variants_without_duplicates() -> None:
    plan = ConceptPlan(
        "used", ("初值问题", "解"), {"初值问题": ("初值问题 定义", "ivp"), "解": ("解 唯一",)}
    )
    queries = ConceptCoverage.round_one_queries(plan, "初值问题")
    assert (
        "初值问题 称为" in queries
        and "所谓初值问题" in queries
        and "初值问题 is called" not in queries
    )
    assert len(queries) == len(set(queries))
    latin = ConceptCoverage.round_one_queries(
        ConceptPlan("used", ("compact",), {"compact": ("compact set",)}), "compact"
    )
    assert "compact is called" in latin and "compact is defined as" in latin
    assert not any("称为" in q or "所谓" in q for q in latin)
    assert queries[:2] == ["初值问题 定义", "ivp"]


def test_trace_rows_follow_the_exclusion_filter(tmp_path: Path) -> None:
    question = "比较 线性相关 和 维数 的 关系"
    rows = [c1.doc("cha.md", None, f"线性相关 第{i} 段 说明", page_index=i) for i in range(3)]
    rows += [c1.doc("cha.md", None, f"维数 第{i} 段 说明", page_index=10 + i) for i in range(3)]
    rig = C.build_rig(
        tmp_path,
        {"cha.md": rows},
        question=question,
        config=C.make_config(),
        concept_replies=[c1.concept_reply({"线性相关": ["线性相关"], "维数": ["维数"]})],
        sub_scores={"线性相关": 3.0, "维数": 3.0},
        whole=lambda text: 3.0,
    )
    first = C.run_search(rig, question, C.INTENT_CONCEPT)
    held = [s["chunk_id"] for s in first["sources"]][:2]
    again = C.run_search(rig, question, C.INTENT_CONCEPT, exclude_chunk_ids=held)
    shown = [row["chunk_id"] for row in again["sources"]]
    assert not set(held) & set(shown)
    assert shown == [s["chunk_id"] for s in again["sources"]]
