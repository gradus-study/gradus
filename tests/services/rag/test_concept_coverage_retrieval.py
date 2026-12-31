"""``retrieval.concept_coverage`` through the real library_search search path (offline).

Reuses the frozen concept gate rig (loaded by path, read only).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("library_search")

ROOT = Path(__file__).resolve().parents[3]
GATES = ROOT / "tests" / "acceptance" / "cross_chapter_concepts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


C = _load("concept_gate_coverage", GATES / "test_cross_chapter_concepts_concept.py")
c1 = C.c1

QUESTION = "比较 线性相关 和 维数 的 关系"
CONCEPTS = ["线性相关", "维数"]


def _rig(tmp_path: Path, rows: list[Any], sub_scores: dict[str, float]) -> Any:
    return C.build_rig(
        tmp_path,
        {"cha.md": rows},
        question=QUESTION,
        config=C.make_config(),
        # One reply per search (the exclusion test searches twice).
        concept_replies=[c1.concept_reply({"线性相关": ["线性相关"], "维数": ["维数"]})] * 2,
        sub_scores=sub_scores,
        whole=lambda text: 3.0,
    )


def _rows() -> list[Any]:
    rows = [c1.doc("cha.md", None, f"线性相关 第{i} 段 说明", page_index=i) for i in range(3)]
    rows += [c1.doc("cha.md", None, f"维数 第{i} 段 说明", page_index=10 + i) for i in range(3)]
    return rows


def _returned_by_material(result: dict[str, Any]) -> dict[str, int]:
    return {
        concept: sum(concept in row["text"] for row in result["sources"]) for concept in CONCEPTS
    }


def _fake_rerank(monkeypatch, scores):
    from deeptutor.services.rag.pipelines.library_search import search

    original = search.library_search_client

    class ScoringClient:
        async def search(self, payload):
            response = await original().search(payload)
            for item in response["results"]:
                text = item["passage"]["text"]
                item["match_score"] = next((s for c, s in scores.items() if c in text), 0.0)
            return response

    monkeypatch.setattr(search, "library_search_client", lambda: ScoringClient())


def test_multi_mode_rows_follow_the_coverage_owner_and_state(tmp_path, monkeypatch) -> None:
    scores = {"线性相关": 0.9, "维数": 0.8}
    _fake_rerank(monkeypatch, scores)
    rig = _rig(tmp_path, _rows(), scores)
    result = C.run_search(rig, QUESTION, C.INTENT_CONCEPT)
    coverage = result["retrieval"]["concept_coverage"]
    assert result["retrieval"]["concept_plan"]["status"] == "used"
    assert [row["concept"] for row in coverage] == CONCEPTS
    assert all(set(row) == {"concept", "qualified", "returned", "covered"} for row in coverage)
    assert all(row["covered"] and row["qualified"] == row["returned"] >= 1 for row in coverage)
    assert {row["concept"]: row["returned"] for row in coverage} == _returned_by_material(result)
    assert rig.judge.calls == 0


def test_multi_mode_uncovered_concept_is_reported_from_the_coverage_state(tmp_path, monkeypatch):
    scores = {"线性相关": 0.2, "维数": 0.8}
    _fake_rerank(monkeypatch, scores)
    rig = _rig(tmp_path, _rows(), scores)
    result = C.run_search(rig, QUESTION, C.INTENT_CONCEPT)
    coverage = {row["concept"]: row for row in result["retrieval"]["concept_coverage"]}
    assert coverage["维数"]["covered"] and coverage["维数"]["qualified"] >= 1
    assert not coverage["线性相关"]["covered"] and coverage["线性相关"]["qualified"] == 0
    assert coverage["线性相关"]["returned"] == _returned_by_material(result)["线性相关"]


def test_returned_counts_follow_the_exclusion_filter(tmp_path: Path) -> None:
    rig = _rig(tmp_path, _rows(), {"线性相关": 3.0, "维数": 3.0})
    first = C.run_search(rig, QUESTION, C.INTENT_CONCEPT)
    held = [source["chunk_id"] for source in first["sources"]][:2]
    again = C.run_search(rig, QUESTION, C.INTENT_CONCEPT, exclude_chunk_ids=held)
    assert not set(held) & {source["chunk_id"] for source in again["sources"]}
    assert again["retrieval"]["returned_count"] == len(again["sources"])
    assert all(isinstance(source["score"], (int, float)) for source in again["sources"])
    coverage = again["retrieval"]["concept_coverage"]
    assert {row["concept"]: row["returned"] for row in coverage} == _returned_by_material(again)
    assert all(row["qualified"] == 0 and not row["covered"] for row in coverage)


def test_empty_candidate_path_reports_zero_rows_per_concept(tmp_path: Path) -> None:
    rows = [c1.doc("cha.md", None, f"无关 内容 第{i} 段", page_index=i) for i in range(3)]
    rig = _rig(tmp_path, rows, {"线性相关": 3.0, "维数": 3.0})
    result = C.run_search(rig, QUESTION, C.INTENT_CONCEPT)
    assert result["sources"] == []
    retrieval = result["retrieval"]
    assert retrieval["concept_plan"]["status"] == "used"
    # The early no-candidate return (it has no final_jev_floor block).
    assert retrieval["candidate_count"] == 0 and "final_jev_floor" not in retrieval
    assert retrieval["returned_count"] == 0
    assert retrieval["degraded"] is True
    assert retrieval["qgate"]["max_score"] is None
    assert retrieval["concept_coverage"] == [
        {"concept": concept, "qualified": 0, "returned": 0, "covered": False}
        for concept in CONCEPTS
    ]


def test_inactive_plan_has_no_public_coverage(tmp_path: Path) -> None:
    rig = _rig(tmp_path, _rows(), {"线性相关": 3.0, "维数": 3.0})
    # Default scope: a non-compare intent is not decomposed.
    result = C.run_search(rig, "线性相关 的 定义", C.INTENT_DEFINITION)
    assert result["retrieval"]["concept_plan"]["status"] == "skipped"
    assert "concept_coverage" not in result["retrieval"]


def test_dense_material_aliases_and_multiple_concepts_are_counted_once():
    from deeptutor.services.rag.pipelines.library_search.query_expander import ConceptPlan
    from deeptutor.services.rag.pipelines.library_search.recall import matched_concepts

    plan = ConceptPlan("used", ("线性相关", "维数"), {"线性相关": ("linear dependence",)})
    row = {"content": "LINEAR   dependence 与维数", "score": 0.8}
    row["_concepts"] = matched_concepts(plan, row)
    assert row["_concepts"] == ("线性相关", "维数")
    assert C.LibrarySearchPipeline._public_concept_coverage(plan, {}, [], [row]) == [
        {"concept": c, "qualified": 1, "returned": 1, "covered": True} for c in CONCEPTS
    ]
    assert matched_concepts(plan, {"content": "unrelated broad OR query hit"}) == ()
