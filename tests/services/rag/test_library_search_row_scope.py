"""``RowScope`` inside the real ``library_search`` pipeline over a synthetic knowledge base (no network, stub judge)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys

import pytest

from deeptutor.services.rag.pipelines.library_search.row_scope import PageBounds, RowScope
from tests.services.rag.test_fulltext_index_recall import _Judge, _pipeline

ROOT = Path(__file__).resolve().parents[3]
GATES = ROOT / "tests" / "acceptance" / "cross_chapter_concepts"

pytestmark = pytest.mark.usefixtures("library_search")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


C = _load("concept_gate_row_scope", GATES / "test_cross_chapter_concepts_concept.py")


def _rig(tmp_path: Path):
    return C.build_rig(tmp_path, C.two_concept_documents(), question="特征值", concept_client=False)


def test_sources_carry_a_zero_based_page_index(tmp_path: Path) -> None:
    result = C.run_search(_rig(tmp_path), "特征值", C.INTENT_DEFINITION)
    paged = [s for s in result["sources"] if s.get("page_index") is not None]
    for source in paged:
        assert isinstance(source["page_index"], int) and source["page_index"] >= 0
        assert source["page"] == source["page_index"] + 1


def test_excluded_document_never_returns(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    first = C.run_search(rig, "特征值", C.INTENT_DEFINITION)
    documents = {s["document_key"] for s in first["sources"] if s.get("document_key")}
    assert documents
    blocked = sorted(documents)[0]
    again = C.run_search(
        rig,
        "特征值",
        C.INTENT_DEFINITION,
        row_scope=RowScope(exclude_documents=frozenset({blocked})),
    )
    assert all(s.get("document_key") != blocked for s in again["sources"])
    for figure in again.get("figures") or []:
        assert figure.get("document_key") != blocked


def test_answer_pages_and_page_window_are_hard_filters(tmp_path: Path) -> None:
    rig = _rig(tmp_path)
    first = C.run_search(rig, "特征值", C.INTENT_DEFINITION)
    paged = [s for s in first["sources"] if s.get("page_index") is not None]
    if not paged:  # the synthetic documents are section-located: a page window then keeps nothing
        window = RowScope(page_bounds=PageBounds("any", 0, 10_000))
        assert C.run_search(rig, "特征值", C.INTENT_DEFINITION, row_scope=window)["sources"] == []
        return
    target = paged[0]
    doc, page = target["document_key"], target["page_index"]
    excluded = C.run_search(
        rig,
        "特征值",
        C.INTENT_DEFINITION,
        row_scope=RowScope(exclude_pages={doc: ((page, page),)}),
    )
    assert excluded["sources"]
    assert all(
        not (s.get("document_key") == doc and s.get("page_index") == page)
        for s in excluded["sources"]
    )
    window = RowScope(documents=frozenset({doc}), page_bounds=PageBounds(doc, page, page))
    inside = C.run_search(rig, "特征值", C.INTENT_DEFINITION, row_scope=window)
    assert inside["sources"]
    assert all(
        s.get("document_key") == doc and s.get("page_index") == page for s in inside["sources"]
    )


# ---- windows: a seed on the page before an answer range ---------------------------------------------------

c1 = C.c1
ANSWER = "答案 解答 第300页"


def _paged_book() -> list:
    return [
        c1.doc("a.md", None, "锚点 前半 定理", page_index=299),
        c1.doc("a.md", None, f"后半 结论 {ANSWER}", page_index=300),
    ]


def _window_judge(accepted: bool) -> _Judge:
    def score(text: str) -> float:
        if "\n" in text:  # a window
            return 2.2 if accepted else 1.6
        return 1.3

    return _Judge(score)


def _texts(result: dict) -> str:
    rows = [*result["sources"], *(result["retrieval"].get("window_candidates") or [])]
    return "\n".join(str(row.get("text") or row.get("content") or "") for row in rows)


def test_answer_page_never_joins_a_window(tmp_path: Path) -> None:
    exclusion = RowScope(exclude_pages={"a.md": ((300, 320),)})
    for accepted in (True, False):
        pipeline = _pipeline(tmp_path / str(accepted), _window_judge(accepted), _paged_book())
        result = asyncio.run(pipeline.search("锚点", "books", row_scope=exclusion))
        assert ANSWER not in _texts(result)
        assert all(not row.get("window_of") for row in result["sources"])
        assert not result["retrieval"].get("window_candidates")


def test_scope_page_window_end_is_not_crossed_by_a_window(tmp_path: Path) -> None:
    scope = RowScope(documents=frozenset({"a.md"}), page_bounds=PageBounds("a.md", 290, 299))
    for accepted in (True, False):
        pipeline = _pipeline(tmp_path / str(accepted), _window_judge(accepted), _paged_book())
        result = asyncio.run(pipeline.search("锚点", "books", row_scope=scope))
        assert ANSWER not in _texts(result)
        assert all(source.get("page_index") == 299 for source in result["sources"])
