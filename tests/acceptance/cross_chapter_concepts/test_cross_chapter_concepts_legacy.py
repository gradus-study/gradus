"""Chapter identity and answer-key rows.

Offline only. The pipeline stubs come from test_cross_chapter_concepts_concept.py, loaded by path.
No network, no LLM, no book text, no settings files.

Binding rules: the exercise header is the source field `section_header`;
the chapter number is recovered by bracketing (the number of the first "N ..." chapter heading minus one).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import sys
from typing import Any

import pytest

pytestmark = pytest.mark.usefixtures("library_search")

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_HERE = Path(__file__).resolve().parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


C = _load("concept_gate_legacy", _HERE / "test_cross_chapter_concepts_concept.py")
c1 = C.c1

NOT_IMPLEMENTED = "not implemented yet: {}"
CHAPTER_ONE_EXERCISES = re.compile(r"^(Chapter 1 |第1章 |第一章 )EXERCISES$")
CHAPTER_LABEL = re.compile(r"Chapter \d|第\S{1,4}章")


def _sources_with(result: dict[str, Any], needle: str) -> list[dict[str, Any]]:
    return [s for s in result["sources"] if needle in str(s.get("text") or "")]


def _header(source: dict[str, Any]) -> str:
    return str(source.get("section_header") or "")


# ------------------------------------------------------------------ chapter identity


def _leading_exercise_documents() -> dict[str, list[Any]]:
    """The exercise section stands before the first chapter heading "2 BASIC TOPOLOGY"; the library
    has no heading for chapter 1, so chapter 1 must be recovered by bracketing."""
    return {
        "lead.md": [
            c1.doc("lead.md", None, "正文 说明 第一段 内容", page_index=0),
            c1.doc("lead.md", None, "EXERCISES", page_index=1),
            c1.doc(
                "lead.md",
                None,
                "1. Show that the sum of two even numbers is an even number. rank",
                page_index=2,
            ),
            c1.doc("lead.md", None, "2 BASIC TOPOLOGY", page_index=3),
            c1.doc("lead.md", None, "2.1 Definition 有界 集合 称为 紧 矩阵", page_index=4),
        ]
    }


def test_chapter_one_is_recovered_by_bracketing(tmp_path: Path) -> None:
    """An exercise section before the first "N ..." heading belongs to chapter N-1.
    The exercise row must carry the header "Chapter 1 EXERCISES" (or the Chinese label of chapter 1)."""
    rig = C.build_rig(
        tmp_path, _leading_exercise_documents(), question="第一章习题第 1 题", concept_replies=[]
    )
    result = C.run_search(rig, "第一章习题第 1 题", C.INTENT_DEFINITION)
    rows = _sources_with(result, "sum of two even")
    if not rows:
        pytest.fail("the exercise row of chapter 1 must be returned for the position question")
    header = _header(rows[0])
    if not header:
        pytest.fail(NOT_IMPLEMENTED.format("section_header on the exercise row (chapter identity)"))
    assert CHAPTER_ONE_EXERCISES.match(header), f"chapter 1 recovered by bracketing, got {header!r}"
    assert len(header) <= 120, "header at most 120 characters"


def test_ambiguous_chapter_stays_bare(tmp_path: Path) -> None:
    """The exercise section precedes an appendix heading that carries no number, so the chapter
    is unknown. The header must stay bare (no invented chapter number)."""
    docs = {
        "app.md": [
            c1.doc("app.md", None, "Appendix A 说明 内容", page_index=0),
            c1.doc("app.md", None, "EXERCISES", page_index=1),
            c1.doc(
                "app.md",
                None,
                "1. Show that the sum of two even numbers is an even number. rank",
                page_index=2,
            ),
            c1.doc("app.md", None, "Appendix B 内容 说明", page_index=3),
        ]
    }
    rig = C.build_rig(tmp_path, docs, question="第一章习题第 1 题", concept_replies=[])
    result = C.run_search(rig, "第一章习题第 1 题", C.INTENT_DEFINITION)
    for source in _sources_with(result, "sum of two even"):
        assert not CHAPTER_LABEL.search(_header(source)), (
            f"ambiguous chapter must stay bare, got {_header(source)!r}"
        )


# ------------------------------------------------------------------ answer-key rows


def _answer_key_documents() -> dict[str, list[Any]]:
    rows = [c1.doc("ans.md", None, "Chapter 3 Continuity 说明 内容", page_index=0)]
    rows.append(c1.doc("ans.md", None, "EXERCISES", page_index=1))
    rows.append(
        c1.doc(
            "ans.md",
            None,
            "1. Prove that the image of a compact set is compact. rank",
            page_index=2,
        )
    )
    rows += [c1.doc("ans.md", None, f"正文 说明 内容 第{i}页", page_index=3 + i) for i in range(12)]
    # The answer key of the book end: a standalone back-reference marker, then the answer rows.
    rows.append(c1.doc("ans.md", None, "Exercises 3.2 (p. 2)", page_index=15))
    rows.append(
        c1.doc(
            "ans.md", None, "1. Answer: the image of a compact set is compact. rank", page_index=16
        )
    )
    rows.append(
        c1.doc(
            "ans.md",
            None,
            "2. Answer: the complement is closed since open sets have closed complements. rank",
            page_index=17,
        )
    )
    return {"ans.md": rows}


def test_answer_key_row_is_not_labelled_as_an_exercise_section(tmp_path: Path) -> None:
    """An answer-key row near the book end (marker "Exercises N.N (p. X)" followed by answer rows)
    is not an exercise section: it carries no section_header, and the true exercise row keeps its own header.
    The answer row is reached by the position question (the fixture reproduces the labelling of the answer row with
    the marker)."""
    rig = C.build_rig(
        tmp_path, _answer_key_documents(), question="第三章习题第 1 题", concept_replies=[]
    )
    result = C.run_search(rig, "第三章习题第 1 题", C.INTENT_DEFINITION)
    true_rows = [s for s in _sources_with(result, "image of a compact set is compact. rank")]
    if not true_rows:
        pytest.fail("the true exercise row of chapter 3 must be returned for the position question")
    answers = _sources_with(result, "Answer:")
    if not answers:
        pytest.fail(
            "the answer-key rows must be reached by the position question for this gate to apply"
        )
    for source in answers:
        assert not _header(source), f"answer-key row must not be labelled, got {_header(source)!r}"
